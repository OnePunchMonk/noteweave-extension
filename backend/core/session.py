"""
core/session.py — Redis-backed session state.

Three clean boundaries:
  1. RedisSession (sync)      — used by RQ workers. Publishes to Redis, brpops
                                 from Redis. Knows nothing about WebSockets.
  2. WebSocketBridge (async)  — dumb relay in the FastAPI process. Subscribes to
                                 Redis pubsub, forwards to socket. If the socket
                                 is dead it logs a warning and exits. It NEVER
                                 propagates WS errors upward. The pipeline never
                                 sees a WS failure.
  3. BaseSession (abstract)   — interface that agents program against.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from abc import ABC, abstractmethod

from fastapi import WebSocket
from core.session_store import (
    AsyncSessionStore,
    CLIENT_SIDE_TOOLS,
    SyncSessionStore,
    answer_queue_key,
    buffer_key,
    obs_queue_key,
    permission_queue_key,
)

logger = logging.getLogger(__name__)


# ── Abstract interface (what agents call) ─────────────────────────────────────

class BaseSession(ABC):
    session_id: str
    user: dict
    workspace_path: str
    workspace_summary: str
    state: dict

    @abstractmethod
    async def send(self, msg: dict) -> None: ...

    @abstractmethod
    async def send_agent_switch(self, agent: str, description: str) -> None: ...

    @abstractmethod
    async def send_thought(self, agent: str, text: str) -> None: ...

    @abstractmethod
    async def send_action(self, agent: str, tool: str, args: dict) -> None: ...

    @abstractmethod
    async def send_stream(self, agent: str, text: str) -> None: ...

    @abstractmethod
    async def send_suggested_actions(self, agent: str, actions: list[dict]) -> None: ...

    @abstractmethod
    async def send_paper_progress(
        self, *, slug: str, title: str, phase: str,
        percent: int = 0, md_path: str = "",
    ) -> None: ...

    @abstractmethod
    async def send_context_usage(
        self, *, tokens_used: int, tokens_limit: int,
        compacting: bool = False,
    ) -> None: ...

    @abstractmethod
    async def send_done(self, message: str = "Research complete.") -> None: ...

    @abstractmethod
    async def send_error(self, message: str) -> None: ...

    @abstractmethod
    async def wait_observation(self, tool: str, timeout: float = 0) -> str: ...

    @abstractmethod
    async def wait_user_answer(self, timeout: float = 0) -> str: ...

    # ── Interjection support (default: no-op; RedisSession overrides) ──
    #
    # peek_user_answer drains the answer queue non-blockingly so a background
    # listener can distinguish "reply to ask_user" (pending_kind set) from
    # "unsolicited interjection" (pending_kind empty). push_user_answer
    # requeues a drained item when the classification was wrong.

    async def peek_user_answer(self, timeout: float = 0) -> str | None:
        return None

    async def push_user_answer(self, text: str) -> None:
        return None

    def is_ask_user_pending(self) -> bool:
        return False

    @abstractmethod
    async def send_permission_request(self, agent: str, tool: str, args: dict, summary: str) -> None: ...

    @abstractmethod
    async def wait_permission_decision(self, timeout: float = 0) -> dict: ...

    @abstractmethod
    def get_mode(self) -> str: ...

    @abstractmethod
    def is_tool_remembered(self, tool: str) -> bool: ...

    async def route_client_message(self, msg: dict) -> None:
        """Default routing — subclasses may override."""
        pass


# ── Default pipeline state ────────────────────────────────────────────────────

def _default_state() -> dict:
    return {
        "requirements": "",
        "idea": {},
        "instructions_md": "",
        "papers": [],
        "experiment_results": {},
        "plots": [],
        "draft": "",
        "review": "",
        "cycle_count": 0,
    }


# ── RedisSession (sync — for RQ workers) ─────────────────────────────────────
#
# Contract: publishes to Redis, brpops from Redis. Knows NOTHING about WebSockets.
# If the client is offline, it doesn't know and doesn't care.

class RedisSession(BaseSession):
    """Used by RQ worker processes. All Redis ops are sync (blocking is fine)."""

    # How long to wait for a disconnected client to reconnect before aborting.
    # The extension reconnects aggressively (500ms → 8s), so 2 minutes is generous.
    RECONNECT_GRACE_SECONDS = 120

    def __init__(self, session_id: str, user: dict) -> None:
        from core.redis_client import get_redis_sync

        self.session_id = session_id
        self.user = user
        self.workspace_path = ""
        self.workspace_summary = ""
        self.state = _default_state()
        self._r = get_redis_sync()
        self.store = SyncSessionStore(self._r, session_id)

        # Restore state from Redis if it exists
        self.state.update(self.store.load_pipeline_state())

        meta = self.store.load_state_meta()
        if meta:
            self.workspace_path = meta.get("workspace_path", "")
            self.workspace_summary = meta.get("workspace_summary", "")

        logger.info("[worker:%s] RedisSession created (workspace=%s)",
                    session_id, self.workspace_path or "(none)")

    def _publish(self, msg: dict) -> None:
        # append_event writes to msg_buffer FIRST (reliable), then publishes
        # to the live channel (best-effort). If publish fails, message is safe.
        self.store.append_event(msg, publish_live=True)

    def save_state(self) -> None:
        """Persist pipeline state back to Redis."""
        self.store.save_pipeline_state(self.state)
        logger.debug("[worker:%s] Pipeline state saved", self.session_id)

    # ── Send (publish to Redis — web process relays to WS) ──

    async def send(self, msg: dict) -> None:
        self._publish(msg)

    async def send_agent_switch(self, agent: str, description: str) -> None:
        logger.info("[worker:%s] Agent switch → %s: %s", self.session_id, agent, description[:80])
        self.store.update_runtime(status="running", current_agent=agent)
        self._publish({"type": "agent_switch", "agent": agent, "description": description})

    async def send_thought(self, agent: str, text: str) -> None:
        logger.debug("[worker:%s] Thought from %s: %.80s", self.session_id, agent, text)
        self.store.update_runtime(status="running", current_agent=agent)
        self._publish({"type": "thought", "agent": agent, "text": text})

    async def send_action(self, agent: str, tool: str, args: dict) -> None:
        # Per-session path scoping. Every file action that touches the
        # agent-managed .noteweave/ surface (context_*.md, instructions.md,
        # papers_found.md, papers/<slug>/..., etc.) is rewritten to
        # `.noteweave/sessions/<session_id>/<rest>` so two chats on the same
        # workspace never overwrite each other's context. See
        # utils.session_paths for the scope rules. memory.md and user files
        # are NOT rewritten — they stay global by design.
        #
        # Migration of any existing global file into the session subfolder
        # happens once-per-session in pipeline.run_pipeline before the agent
        # loop starts — see services/pipeline.py::_migrate_session_paths.
        # Doing it here would race with in-flight read_file observations
        # and steal the agent's tool results.
        if tool in ("write_file", "write_file_binary", "read_file", "list_files", "grep_file") and isinstance(args, dict):
            path = args.get("path")
            if isinstance(path, str) and path:
                try:
                    from utils.session_paths import session_scoped_path
                    new_path = session_scoped_path(path, self.session_id)
                    if new_path != path:
                        args = dict(args)
                        args["path"] = new_path
                except Exception:
                    pass

        if tool == "ask_user":
            logger.info("[worker:%s] %s → ask_user: %.80s",
                        self.session_id, agent, args.get("question", ""))
            self.store.update_runtime(status="waiting_input", current_agent=agent)
            self.store.set_pending(kind="ask_user", question=args.get("question", ""), tool=tool, agent=agent, args=args)
        elif tool in CLIENT_SIDE_TOOLS:
            logger.info("[worker:%s] %s → client tool: %s", self.session_id, agent, tool)
            self.store.update_runtime(status="waiting_tool", current_agent=agent)
            self.store.set_pending(kind="client_tool", tool=tool, agent=agent, args=args)
        else:
            logger.debug("[worker:%s] %s → server tool: %s", self.session_id, agent, tool)
            self.store.update_runtime(status="running", current_agent=agent)
            self.store.clear_pending()
        # Stamp the most recent write target so wait_observation can emit
        # an inline open-file CTA when the matching observation lands.
        # Only writes carry a path we'd want to surface immediately.
        if tool in ("write_file", "write_file_binary"):
            self._last_write_path = str(args.get("path") or "")
        self._publish({"type": "action", "agent": agent, "tool": tool, "args": args})


    async def send_stream(self, agent: str, text: str, history_exclude: bool = False) -> None:
        self.store.update_runtime(status="running", current_agent=agent)
        msg = {"type": "stream", "agent": agent, "text": self._scope_paths_in_text(text)}
        # history_exclude: informational streams (paper lists, work-done dumps)
        # that should display live but NOT be replayed as assistant context on
        # the next turn — otherwise the model regurgitates them verbatim.
        if history_exclude:
            msg["_history_exclude"] = True
        self._publish(msg)

    # Match unscoped `.noteweave/<rest>` paths the LLM writes in prose, e.g.
    # `.noteweave/papers/<slug>/analysis.md` or `.noteweave/instructions.md`.
    # Captures an optional leading `./`. Stops at whitespace, backtick, or
    # closing paren/bracket so we don't swallow trailing markdown.
    _NOTEWEAVE_PATH_RE = re.compile(r"(?<![\w/])(\./)?\.noteweave/[^\s`)\]}>,]+")

    def _scope_paths_in_text(self, text: str) -> str:
        """Rewrite any unscoped `.noteweave/...` path the agent mentions in
        its prose to the session-scoped physical location, so click-to-open
        in the FE resolves to the real file.

        The agent's prompt uses logical paths (`.noteweave/papers/<slug>/
        analysis.md`) but the actual write landed at
        `.noteweave/sessions/<sid>/papers/<slug>/analysis.md` (see
        send_action's scoping). Without this rewrite the prose path 404s on
        click and the FE existence-check renders it as plain code, not a
        clickable pill. Idempotent: session_scoped_path no-ops on already-
        scoped paths and on never-scope paths (memory.md, chats/).
        """
        if not text or ".noteweave/" not in text:
            return text

        # Webapp clients have no filesystem — `.noteweave/...` paths are
        # meaningless internal session paths there. Replace them with friendly
        # names so the agent's prose reads cleanly (and never leaks
        # `.noteweave/sessions/<sid>/...` garbage into the chat or into the
        # next turn's history context).
        if getattr(self, "_host_app", None) == "NoteweaveWebApp":
            def _friendly(m: "re.Match[str]") -> str:
                raw = m.group(0).lower()
                if "papers_found" in raw:        return "the paper list"
                if "instructions.md" in raw:     return "the experimental plan"
                if "deep-analysis" in raw or "deep_analysis" in raw: return "the analysis"
                if "/analysis.md" in raw or "_analysis" in raw:      return "its analysis"
                if "paper.pdf" in raw:           return "the paper PDF"
                if "metadata.json" in raw:       return "the metadata"
                return "the file"
            try:
                return self._NOTEWEAVE_PATH_RE.sub(_friendly, text)
            except Exception:
                return text

        # Extension clients: rewrite logical paths to session-scoped physical
        # paths so click-to-open resolves to the real file.
        from utils.session_paths import session_scoped_path

        def _repl(m: "re.Match[str]") -> str:
            raw = m.group(0)
            # Strip leading ./ for the scoper, re-attach after.
            lead = ""
            logical = raw
            if logical.startswith("./"):
                lead, logical = "./", logical[2:]
            scoped = session_scoped_path(logical, self.session_id)
            return lead + scoped

        try:
            return self._NOTEWEAVE_PATH_RE.sub(_repl, text)
        except Exception:
            return text

    async def send_suggested_actions(self, agent: str, actions: list[dict]) -> None:
        """Emit a row of CTA buttons.

        Two shapes:
          - File shortcut: `{label, path, [hint]}` — click opens the
            workspace file in VS Code via the host's open_file plumbing.
          - Command pill (legacy): `{label, command, [hint]}` — click
            submits `command` as a new user message.

        The frontend's `appendSuggestedActions` handles both. At least
        one of `path` or `command` is required.
        """
        if not actions:
            return
        cleaned: list[dict] = []
        for a in actions:
            if not isinstance(a, dict):
                continue
            label = (a.get("label") or "").strip()
            path = (a.get("path") or "").strip()
            command = (a.get("command") or "").strip()
            if not label or not (path or command):
                continue
            entry: dict = {"label": label[:80]}
            if path:
                # FE click-to-open targets the literal path we send. Apply
                # session-scoping so a CTA pointing at "analysis.md" opens
                # the session's actual file, not a stale global one from
                # another chat. See _fe_scoped_path docstring.
                entry["path"] = self._fe_scoped_path(path)[:512]
            if command:
                entry["command"] = command[:2000]
            hint = (a.get("hint") or "").strip()
            if hint:
                entry["hint"] = hint[:200]
            cleaned.append(entry)
        if not cleaned:
            return
        # Publish live-only — do NOT buffer in msg_buffer. suggested_actions
        # are ephemeral CTAs (file shortcuts, command pills). Buffering causes
        # stale "Found N papers" / "View all papers" buttons to re-appear on
        # reconnect after the pipeline has already moved on to analysis/writing.
        import json as _json
        self.store.redis.publish(
            f"channel:session:{self.session_id}",
            _json.dumps({"type": "suggested_actions", "agent": agent, "actions": cleaned}),
        )

    def _fe_scoped_path(self, path: str) -> str:
        """Apply session path-scoping to a path before it leaves for the FE.

        Callers (send_paper_progress, send_suggested_actions, inline-CTA
        emitter) hand us logical `.noteweave/papers/<slug>/analysis.md`
        paths but the actual write happened at the session-scoped
        location `.noteweave/sessions/<sid>/papers/<slug>/analysis.md`.
        If we leak the unscoped path to the FE, the click-to-open
        handler hits a 404. Centralizing the rewrite here keeps every
        FE-facing path consistent with send_action's actual writes.
        """
        if not path:
            return path
        try:
            from utils.session_paths import session_scoped_path
            return session_scoped_path(path, self.session_id)
        except Exception:
            return path

    async def send_paper_progress(
        self, *, slug: str, title: str, phase: str,
        percent: int = 0, md_path: str = "",
    ) -> None:
        """Emit a per-paper progress event for the loading-bar tray UI.

        phase: "start" | "progress" | "done" | "error"
        percent: 0-100, monotonic per slug
        md_path: workspace-relative path written when phase=="done"
        """
        # Live-only — paper_progress events are ephemeral tray state.
        # Buffering them causes stale progress bars to re-render on reconnect.
        import json as _json
        self.store.redis.publish(
            f"channel:session:{self.session_id}",
            _json.dumps({
                "type": "paper_progress",
                "slug": slug,
                "title": title,
                "phase": phase,
                "percent": int(percent),
                "md_path": self._fe_scoped_path(md_path),
            }),
        )

    async def send_context_usage(
        self, *, tokens_used: int, tokens_limit: int,
        compacting: bool = False,
    ) -> None:
        """Emit a context-usage event for the meter UI."""
        used = max(0, int(tokens_used))
        limit = max(1, int(tokens_limit))
        pct = max(0, min(100, int(round((used / limit) * 100))))
        self._publish({
            "type": "context_usage",
            "tokens_used": used,
            "tokens_limit": limit,
            "percent": pct,
            "compacting": bool(compacting),
        })

    async def send_done(self, message: str = "Research complete.") -> None:
        logger.info("[worker:%s] Pipeline done: %s", self.session_id, message)
        self.store.update_runtime(status="done", current_agent="", last_error="")
        self.store.clear_pending()
        self._publish({"type": "done", "message": message})
        self.save_state()
        # Generate a chat title off the first user↔agent exchange. Idempotent
        # (skips if title already set), fire-and-forget so pipeline completion
        # is never blocked on it. Any exception is swallowed inside the util.
        # The title gets published as `{type: "chat_title", title}` — the
        # client writes it to disk alongside the chat history it maintains.
        try:
            from utils.chat_title import generate_title_for_session

            await generate_title_for_session(self)
        except Exception as e:
            logger.debug("[worker:%s] chat title hook failed (non-fatal): %s",
                         self.session_id, e)

    async def send_error(self, message: str) -> None:
        logger.error("[worker:%s] Pipeline error: %s", self.session_id, message)
        self.store.update_runtime(status="error", last_error=message)
        self.store.clear_pending()
        self._publish({"type": "error", "message": message})

    # ── Receive (block on Redis list) ──
    #
    # If client disconnects, we wait RECONNECT_GRACE_SECONDS for it to come back.
    # The extension auto-reconnects and re-sends any pending observation.
    # Only abort if the client is truly gone.

    def _is_client_connected(self) -> bool:
        return self.store.is_client_connected()

    def _wait_for_reconnect(self) -> bool:
        """Block up to RECONNECT_GRACE_SECONDS, polling every 2s. Returns True if reconnected."""
        deadline = time.monotonic() + self.RECONNECT_GRACE_SECONDS
        logger.info("[worker:%s] Client disconnected — waiting up to %ds for reconnect",
                    self.session_id, self.RECONNECT_GRACE_SECONDS)
        while time.monotonic() < deadline:
            time.sleep(2)
            if self._is_client_connected():
                logger.info("[worker:%s] Client reconnected!", self.session_id)
                return True
        logger.warning("[worker:%s] Client did not reconnect within %ds — aborting",
                       self.session_id, self.RECONNECT_GRACE_SECONDS)
        return False

    async def wait_observation(self, tool: str, timeout: float = 0) -> str:
        logger.debug("[worker:%s] Waiting for observation (tool=%s, timeout=%s)",
                     self.session_id, tool, timeout or 300)
        t = int(timeout) if timeout > 0 else 300
        total_waited = 0
        check_interval = min(30, t)

        while total_waited < t:
            if not self._is_client_connected():
                if not self._wait_for_reconnect():
                    raise asyncio.CancelledError("Session disconnected")

            key = obs_queue_key(self.session_id)
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, lambda: self._r.brpop(key, timeout=check_interval)
            )
            if result is not None:
                # Observation arrived — clear pending action
                self.store.clear_pending()
                logger.debug("[worker:%s] Observation received for tool=%s (len=%d)",
                             self.session_id, tool, len(result[1]))
                # Inline file-shortcut CTA: when a write_file /
                # write_file_binary succeeds, emit a single open-file
                # button right next to the "Wrote file" row so the user
                # can jump into the artifact without waiting for the
                # whole pipeline turn to finish. The end-of-turn batch
                # in pipeline._emit_suggested_actions handles dedup at
                # turn close, so re-emitting paths is fine.
                try:
                    await self._maybe_emit_inline_file_cta(tool, result[1])
                except Exception as e:
                    logger.warning("inline_file_cta failed: %s", e)
                return result[1]
            total_waited += check_interval
            logger.debug("[worker:%s] Still waiting for observation (tool=%s, waited=%ds/%ds)",
                         self.session_id, tool, total_waited, t)

        logger.warning("[worker:%s] Observation timeout for tool=%s after %ds",
                       self.session_id, tool, t)
        return ""

    # Debounce window for inline file CTAs. If the agent rewrites the same
    # path within this window (e.g. papers_found.md across three searches),
    # the pending CTA is cancelled and a fresh one is scheduled — so the
    # user sees exactly ONE button per file, emitted only after the agent
    # stops writing to it.
    _INLINE_CTA_DEBOUNCE_S = 3.0

    async def _maybe_emit_inline_file_cta(self, tool: str, obs: str) -> None:
        """Schedule a debounced CTA emission for the just-written file.

        Behaviour:
          • Each successful write_file / write_file_binary on a user-facing
            path schedules a 3s-delayed CTA emission.
          • A second write to the same path within the window cancels the
            pending task and reschedules — so only the LAST write fires
            the CTA. This stops a 3-search turn from showing 3 duplicate
            "papers_found.md" buttons.
          • Once the CTA fires for a path, that path is marked as
            already-emitted; future writes to it in the same session are
            silent. (User can still re-click the original button to get
            the latest content on disk.)

        Skips internal/machine files (context_*.md, metadata.json).
        """
        if tool not in ("write_file", "write_file_binary"):
            return
        # Observation shape: JSON like {"success":true} (no space — the
        # client uses JSON.stringify) on success, or an error string.
        # Tolerate both spacing styles defensively.
        if not obs:
            return
        if '"success":true' not in obs and '"success": true' not in obs:
            return
        path = getattr(self, "_last_write_path", "")
        if not path:
            return
        # Hide internal / machine files. Anything else surfaces.
        skip_patterns = (
            "context_orchestrator.md",
            "context_scoping.md",
            "context_planner.md",
            "context_hypothesis.md",
            "context_coding.md",
            "context_draft.md",
            "context_review.md",
            "/metadata.json",
        )
        if any(p in path for p in skip_patterns):
            return

        # Lazy-init per-session state.
        if not hasattr(self, "_inline_cta_emitted"):
            self._inline_cta_emitted: set[str] = set()
        if not hasattr(self, "_inline_cta_pending"):
            self._inline_cta_pending: dict[str, "asyncio.Task"] = {}

        # Already emitted earlier in this session — don't re-emit, even
        # if a fresh write came in. (User can re-click the original
        # button; clicks always open the latest content on disk.)
        if path in self._inline_cta_emitted:
            return

        # Cancel any pending debounced emit for this path — the new write
        # restarts the clock.
        pending = self._inline_cta_pending.get(path)
        if pending is not None and not pending.done():
            pending.cancel()

        logger.info(
            "[worker:%s] inline_file_cta scheduled (debounce=%ss) for tool=%s path=%s",
            self.session_id, self._INLINE_CTA_DEBOUNCE_S, tool, path,
        )

        async def _emit_after_debounce() -> None:
            try:
                await asyncio.sleep(self._INLINE_CTA_DEBOUNCE_S)
            except asyncio.CancelledError:
                return
            # Re-check the already-emitted set in case another path-write
            # races us during the sleep window.
            if path in self._inline_cta_emitted:
                return
            self._inline_cta_emitted.add(path)
            self._inline_cta_pending.pop(path, None)
            label = self._cta_label_for_path(path)
            logger.info(
                "[worker:%s] inline_file_cta firing label=%r path=%s",
                self.session_id, label, path,
            )
            try:
                await self.send_suggested_actions("inline", [{
                    "label": label,
                    "path": path,
                    "hint": path,
                }])
            except Exception as e:
                logger.warning("inline_file_cta emit failed: %s", e)

        task = asyncio.create_task(_emit_after_debounce())
        self._inline_cta_pending[path] = task

    def _cta_label_for_path(self, path: str) -> str:
        """Map a workspace-relative path to a user-facing CTA label.

        Resolved titles (from session state) preferred over slugs so the
        button reads "Read analysis: AlignUI" instead of
        "Read analysis: alignui_a_method_for_designing_…".
        """
        def _title_for_slug(slug: str) -> str:
            try:
                state = getattr(self, "state", None) or {}
                records = state.get("paper_records") or []
                for rec in records:
                    if isinstance(rec, dict) and rec.get("slug") == slug:
                        t = (rec.get("title") or "").strip()
                        if t:
                            return t
                found = state.get("found_papers") or []
                for fp in found:
                    if not isinstance(fp, dict):
                        continue
                    aid = (fp.get("arxiv_id") or "").replace(".", "").replace("/", "").lower()
                    if aid == slug:
                        t = (fp.get("title") or "").strip()
                        if t:
                            return t
            except Exception:
                pass
            return ""

        def _shorten(s: str, n: int = 55) -> str:
            s = " ".join((s or "").split())
            return s if len(s) <= n else s[: n - 1] + "…"

        if path.endswith("instructions.md"):
            return "View the experimental plan"
        if path.endswith("deep-analysis.md") and "/papers/" not in path:
            return "Open the combined analysis of all papers"
        if "/papers/" in path and path.endswith("/analysis.md"):
            slug = path.rsplit("/papers/", 1)[-1].split("/", 1)[0]
            t = _title_for_slug(slug)
            return f"Read analysis: {_shorten(t)}" if t else "Read the paper analysis"
        if "/papers/" in path and path.endswith("/paper.pdf"):
            slug = path.rsplit("/papers/", 1)[-1].split("/", 1)[0]
            t = _title_for_slug(slug)
            return f"Open paper: {_shorten(t)}" if t else "Open the downloaded paper"
        if path.endswith("papers_found.md"):
            return "View all papers"
        if path.endswith("context_exploration.md"):
            return "Open report"
        # Fallback for any other workspace file. NEVER show the raw
        # filename — slug-based names like
        # `alignui_a_method_2401_12345.md` read as gibberish to users.
        # Use a clean human label derived from the file type instead.
        if path.endswith(".md"):
            return "Open document"
        if path.endswith(".pdf"):
            return "Open PDF"
        return "Open file"

    async def wait_user_answer(self, timeout: float = 0) -> str:
        logger.debug("[worker:%s] Waiting for user answer (timeout=%s)",
                     self.session_id, timeout or 300)
        t = int(timeout) if timeout > 0 else 300
        total_waited = 0
        check_interval = min(30, t)

        while total_waited < t:
            if not self._is_client_connected():
                if not self._wait_for_reconnect():
                    raise asyncio.CancelledError("Session disconnected")

            key = answer_queue_key(self.session_id)
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, lambda: self._r.brpop(key, timeout=check_interval)
            )
            if result is not None:
                self.store.clear_pending()
                logger.debug("[worker:%s] User answer received (len=%d)",
                             self.session_id, len(result[1]))
                return result[1]
            total_waited += check_interval

        logger.warning("[worker:%s] User answer timeout after %ds", self.session_id, t)
        return ""

    # ── Interjection primitives ──────────────────────────────────────────
    #
    # peek_user_answer: BRPOP with a short timeout. Returns None when the
    # queue stays empty. Unlike wait_user_answer it does NOT clear the
    # pending state — whoever consumes the value decides whether this was
    # a genuine answer or an interjection.
    #
    # push_user_answer: RPUSH puts an item at the "next to consume" end
    # (wait_user_answer / peek_user_answer use BRPOP which pops from the
    # right). Used to requeue a drained answer after discovering it was a
    # reply to a freshly-set ask_user.
    #
    # is_ask_user_pending: reads pending_kind from the runtime hash. The
    # interjection listener consults this before treating a drained item
    # as a fresh interjection.

    async def peek_user_answer(self, timeout: float = 0) -> str | None:
        t = max(1, int(timeout)) if timeout > 0 else 1
        key = answer_queue_key(self.session_id)
        # brpop is a blocking Redis call — run in executor so it doesn't
        # freeze the asyncio event loop thread.
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, lambda: self._r.brpop(key, timeout=t))
        if result is None:
            return None
        return result[1]

    async def push_user_answer(self, text: str) -> None:
        # rpush puts the item at the "brpop end" so the next consumer sees it.
        # Does NOT touch pending state — this is a requeue, not a fresh arrival.
        self._r.rpush(answer_queue_key(self.session_id), text)

    def is_ask_user_pending(self) -> bool:
        from core.session_store import runtime_key
        kind = self._r.hget(runtime_key(self.session_id), "pending_kind")
        if isinstance(kind, bytes):
            kind = kind.decode("utf-8", errors="replace")
        return (kind or "") == "ask_user"

    # ── Permission channel (ask-mode) ──

    async def send_permission_request(self, agent: str, tool: str, args: dict, summary: str) -> None:
        logger.info("[worker:%s] %s → permission_request: %s",
                    self.session_id, agent, tool)
        self.store.update_runtime(status="waiting_permission", current_agent=agent)
        self.store.set_pending(kind="permission_request", tool=tool, agent=agent, args=args)
        self._publish({
            "type": "permission_request",
            "agent": agent,
            "tool": tool,
            "args": args,
            "summary": summary,
        })

    async def wait_permission_decision(self, timeout: float = 0) -> dict:
        logger.debug("[worker:%s] Waiting for permission decision (timeout=%s)",
                     self.session_id, timeout or 300)
        t = int(timeout) if timeout > 0 else 300
        total_waited = 0
        check_interval = min(30, t)

        while total_waited < t:
            if not self._is_client_connected():
                if not self._wait_for_reconnect():
                    raise asyncio.CancelledError("Session disconnected")

            result = self._r.brpop(permission_queue_key(self.session_id), timeout=check_interval)
            if result is not None:
                self.store.clear_pending()
                try:
                    return json.loads(result[1])
                except Exception:
                    return {"approved": False, "reason": "Invalid decision payload"}
            total_waited += check_interval

        logger.warning("[worker:%s] Permission decision timeout after %ds", self.session_id, t)
        return {"approved": False, "reason": "Timeout waiting for user decision"}

    def get_mode(self) -> str:
        return self.store.get_mode()

    def is_tool_remembered(self, tool: str) -> bool:
        return self.store.is_tool_remembered(tool)


# ── WebSocketBridge (async — dumb relay in FastAPI process) ──────────────────
#
# Contract: subscribes to Redis pubsub, forwards to socket. If the socket is
# dead, it logs a warning and exits cleanly. It NEVER propagates WS errors.
# Messages are already safe in Redis msg_buffer.

class WebSocketBridge:
    """
    Dumb relay: Redis ↔ WebSocket.

    NOT a BaseSession — agents never touch this. It only exists in the web process
    to shuttle bytes between Redis and the WebSocket.
    """

    def __init__(self, ws: WebSocket, session_id: str, user: dict) -> None:
        self.ws = ws
        self.session_id = session_id
        self.user = user
        self._redis = None
        self.store: AsyncSessionStore | None = None
        logger.debug("[relay:%s] WebSocketBridge created (user=%s)",
                     session_id, user.get("user_id", "?"))

    async def _get_redis(self):
        if self._redis is None:
            from core.redis_client import get_redis
            self._redis = await get_redis()
            self.store = AsyncSessionStore(self._redis, self.session_id)
        return self._redis

    # ── Init / state ──

    async def init_redis_state(self, host_app: str | None = None) -> None:
        """Store session metadata in Redis so workers can read it.

        host_app — IDE name reported by the extension on WS connect (e.g.
        'Visual Studio Code', 'Cursor', 'Windsurf'). Stashed on the bridge
        instance so every subsequent touch (heartbeats + messages) keeps
        this host's score fresh in the active-hosts sorted set. Without
        re-passing it, only the first connect would register the IDE and a
        long-running session would expire it.
        """
        self._host_app = host_app
        await self._get_redis()
        assert self.store is not None
        await self.store.initialize_session(self.user, "", "")
        # Mark the user as "active now" — dashboard status pill reads this.
        await self.store.touch_user_last_seen(
            self.user.get("user_id", ""), host_app=host_app,
        )
        logger.info("[relay:%s] Redis state initialized", self.session_id)

    async def record_user_message(self, text: str, *, source: str = "message") -> None:
        await self._get_redis()
        assert self.store is not None
        await self.store.append_user_message(text, source)
        logger.debug("[relay:%s] Recorded user message (source=%s): %.80s",
                     self.session_id, source, text)

    async def get_snapshot(self) -> dict:
        await self._get_redis()
        assert self.store is not None
        snap = await self.store.get_snapshot()
        logger.debug("[relay:%s] Snapshot: status=%s, pipeline_active=%s, pending=%s",
                     self.session_id, snap.get("status"), snap.get("pipeline_active"),
                     snap.get("pending_input", {}).get("kind") if snap.get("pending_input") else None)
        return snap

    async def has_buffered_history(self) -> bool:
        await self._get_redis()
        assert self.store is not None
        return await self.store.has_buffered_history()

    async def is_pipeline_active(self) -> bool:
        await self._get_redis()
        assert self.store is not None
        return await self.store.is_pipeline_active()

    # ── Send to client (best-effort — WS may be dead) ──

    async def send_json(self, msg: dict) -> bool:
        """Send a JSON message to the WebSocket. Returns False if WS is dead."""
        try:
            await self.ws.send_text(json.dumps(msg))
            return True
        except (OSError, Exception) as exc:
            logger.warning("[relay:%s] send_json failed (type=%s): %s",
                           self.session_id, msg.get("type", "?"), exc)
            return False

    # ── Replay buffered messages on reconnect ──

    async def replay_missed(self, last_index: int = 0) -> int:
        """Replay buffered messages the client missed. Returns new index."""
        await self._get_redis()
        assert self.store is not None
        new_index = await self.store.replay_history(self.ws, last_index)
        logger.info("[relay:%s] Replayed %d buffered messages (index %d → %d)",
                    self.session_id, new_index - last_index, last_index, new_index)
        return new_index

    # ── Relay: Redis pubsub → WebSocket (runs as background task) ──
    #
    # If WS is dead, log and exit. Messages are already in msg_buffer.
    # The pipeline never sees this failure.

    async def relay_from_pubsub(self, pubsub, skip_until_buffer_index: int = 0) -> None:
        """Forward live pubsub messages to WebSocket.

        Args:
            pubsub: pre-subscribed Redis pubsub (subscribed BEFORE replay to
                     avoid missing messages published during replay).
            skip_until_buffer_index: messages already sent by replay_missed up
                     to this buffer index. Any pubsub message whose stamped
                     `_buffer_index` ≤ this value is a duplicate of what we
                     already sent via replay; drop it.

        Every published payload (see AsyncSessionStore.append_event) is
        stamped with `_buffer_index` — a 1-based slot number assigned at
        rpush time. This lets us do O(1) dedup against replayed buffer
        content without tracking state client-side.
        """
        logger.info(
            "[relay:%s] Pubsub relay started (skip_until=%d)",
            self.session_id, skip_until_buffer_index,
        )
        msg_count = 0
        dup_count = 0
        try:
            async for msg in pubsub.listen():
                if msg["type"] != "message":
                    continue
                msg_count += 1
                raw = msg["data"]
                # Decode once; we need to check `_buffer_index` before
                # forwarding. If the payload is malformed or unstamped (old
                # producer), fall back to forward-through behavior.
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    idx = parsed.get("_buffer_index")
                    # Drop pubsub messages whose slot was already replayed.
                    if isinstance(idx, int) and idx <= skip_until_buffer_index:
                        dup_count += 1
                        logger.debug(
                            "[relay:%s] Skipping dup msg #%d (idx=%d ≤ skip=%d)",
                            self.session_id, msg_count, idx, skip_until_buffer_index,
                        )
                        continue
                    # Strip the internal marker before forwarding so the
                    # client never sees it (and it doesn't leak into any
                    # disk logs the client maintains).
                    parsed.pop("_buffer_index", None)
                    out = json.dumps(parsed)
                else:
                    out = raw  # pass-through for unexpected shapes
                parsed_type = parsed.get("type", "?") if isinstance(parsed, dict) else "?"
                logger.debug("[relay:%s] Forwarding msg #%d (type=%s)",
                             self.session_id, msg_count, parsed_type)
                try:
                    await self.ws.send_text(out)
                except (OSError, Exception):
                    # WS dead — exit silently. Message is safe in Redis buffer.
                    logger.info("[relay:%s] WS dead after %d msgs — exiting (messages safe in buffer)",
                                self.session_id, msg_count)
                    break
        except asyncio.CancelledError:
            logger.debug("[relay:%s] Relay cancelled after %d msgs", self.session_id, msg_count)
        finally:
            logger.info(
                "[relay:%s] Relay stopped after %d msgs (%d dedup'd) — unsubscribing",
                self.session_id, msg_count, dup_count,
            )
            await pubsub.unsubscribe(f"channel:session:{self.session_id}")
            await pubsub.aclose()

    # ── Heartbeat: keep WS alive through proxies ──

    async def heartbeat(self, interval: int = 25) -> None:
        """Ping every 25s. If WS is dead, exit silently. Doubles as the
        dashboard-status heartbeat: each ping refreshes user:*:last_seen so
        the 60s active-window stays warm while the WS is healthy."""
        logger.debug("[relay:%s] Heartbeat started (interval=%ds)", self.session_id, interval)
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.ws.send_text('{"type":"ping"}')
                    if self.store is not None:
                        await self.store.touch_user_last_seen(
                            self.user.get("user_id", ""),
                            host_app=getattr(self, "_host_app", None),
                        )
                except (OSError, Exception):
                    logger.info("[relay:%s] Heartbeat failed — WS dead, stopping",
                                self.session_id)
                    break  # WS dead — stop silently
        except asyncio.CancelledError:
            pass

    # ── Route incoming client messages to Redis queues ──

    async def route_client_message(self, msg: dict) -> None:
        await self._get_redis()
        assert self.store is not None
        t = msg.get("type")
        logger.debug("[relay:%s] Routing client message type=%s", self.session_id, t)
        # Activate per-call LLM token logging for handlers running on the
        # WS-relay side (web process). The pipeline-job entry already does
        # this for code running inside RQ workers, but resume-time helpers
        # like `_generate_resume_summary` fire from this relay process and
        # would otherwise have no usage_ctx — their LLM calls would silently
        # not write to llm_usage.jsonl. ContextVars are per-task, so setting
        # it once here covers every handler dispatched from this message.
        try:
            from pathlib import Path
            from services.llm import set_usage_context
            set_usage_context(session_id=self.session_id, runs_dir=Path("runs"))
        except Exception:
            pass
        # Any inbound client chatter means the extension is alive — refresh the
        # dashboard status signal. Covers idle users who aren't getting pings
        # but are actively typing.
        await self.store.touch_user_last_seen(
            self.user.get("user_id", ""),
            host_app=getattr(self, "_host_app", None),
        )

        if t == "workspace_path":
            await self.store.set_workspace_meta(
                msg.get("path", ""), msg.get("workspace_summary", ""))

        elif t == "workspace_scan":
            await self.store.set_workspace_meta(
                workspace_summary=msg.get("summary", ""))

        elif t == "observation":
            logger.info("[relay:%s] Client observation received", self.session_id)
            await self.store.push_observation(msg.get("result", ""))

        elif t in ("message", "user_answer"):
            logger.info("[relay:%s] Client %s received", self.session_id, t)
            await self.store.push_answer(msg.get("text", ""))

        elif t == "approval":
            logger.info("[relay:%s] Client approval: %s", self.session_id, msg.get("decision"))
            await self.store.push_answer(msg.get("decision", "approve"))

        elif t == "tool_approval":
            approved = bool(msg.get("approved", False))
            tool = msg.get("tool", "")
            remember = bool(msg.get("remember", False))
            reason = msg.get("reason", "")
            logger.info("[relay:%s] Tool approval: tool=%s approved=%s remember=%s",
                        self.session_id, tool, approved, remember)
            if approved and remember and tool:
                await self.store.remember_tool(tool)
            decision = {"approved": approved, "tool": tool, "remember": remember, "reason": reason}
            await self.store.push_permission_decision(json.dumps(decision))

        elif t == "mode_change":
            mode = str(msg.get("mode", "auto"))
            if mode not in ("ask", "auto", "plan"):
                mode = "auto"
            logger.info("[relay:%s] Mode change: %s", self.session_id, mode)
            await self.store.set_mode(mode)

        elif t == "rehydrate":
            # Frontend hands us the filtered .noteweave/chats/<sid>.json
            # so we can repopulate msg_buffer for `load_chat_history`. Without
            # this, resuming a session whose Redis state was evicted leaves
            # the agent with no memory of prior turns.
            #
            # Schema: {messages: [{type: "user"|"agent"|"tool_call", ...}, ...]}
            messages = msg.get("messages")
            if isinstance(messages, list):
                logger.info("[relay:%s] Rehydrating %d messages", self.session_id, len(messages))
                await self._rehydrate_msg_buffer(messages)

    async def _rehydrate_msg_buffer(self, messages: list) -> None:
        """Replay a chat-history transcript into the session's msg_buffer.

        Called when the frontend resumes a session whose Redis state has
        been evicted (TTL expired or worker restarted). Without rehydration,
        `pipeline._build_task_with_history` reads an empty buffer and the
        agent acts amnesiac.

        We intentionally check whether the buffer is already populated —
        if a session is being actively used and the user reopens it, the
        Redis state is authoritative; we should NOT clobber it with stale
        disk events.

        Schema we accept (from .noteweave/chats/<sid>.json after the
        host-side migration):
          - {type: "user", text}                              → user_message event
          - {type: "agent", agent, text}                      → stream event
          - {type: "tool_call", tool, agent, args, result_preview?} → action + brief stream event

        Args fields are stringified (the LLM only needs to know "what tool
        ran with what intent", not perfect args replay). result_preview is
        appended inline to the next agent stream so the LLM has a hint of
        what came back.
        """
        try:
            existing_len = await self.store.redis.llen(buffer_key(self.session_id))
        except Exception:
            existing_len = 0
        if existing_len and int(existing_len) > 0:
            logger.info(
                "[relay:%s] msg_buffer already has %d events; skipping rehydrate",
                self.session_id, existing_len,
            )
            return

        if not messages:
            return

        # Pending tool_call result_preview folds into the NEXT agent stream
        # message, so the LLM sees: assistant: [ran search_papers — found 27]
        # followed by the agent's actual reply.
        pending_call_traces: list[str] = []

        for m in messages:
            if not isinstance(m, dict):
                continue
            t = m.get("type")
            if t == "user":
                text = str(m.get("text", "")).strip()
                if text:
                    await self.store.append_event(
                        {"type": "user_message", "text": text, "source": "rehydrate"},
                        publish_live=False,
                    )
            elif t == "agent":
                text = str(m.get("text", "")).strip()
                if not text and not pending_call_traces:
                    continue
                # Prepend any tool-call traces accumulated since the last
                # agent message so the LLM can reconstruct what happened
                # between user turns.
                prefix = ""
                if pending_call_traces:
                    prefix = "\n".join(pending_call_traces) + "\n"
                    pending_call_traces = []
                await self.store.append_event(
                    {
                        "type": "stream",
                        "agent": str(m.get("agent", "")),
                        "text": prefix + text,
                    },
                    publish_live=False,
                )
            elif t == "tool_call":
                tool = str(m.get("tool", "")).strip() or "tool"
                preview = str(m.get("result_preview", "")).strip()
                # One-line trace; LLM doesn't need full args.
                if preview:
                    pending_call_traces.append(f"[ran {tool}: {preview[:120]}]")
                else:
                    pending_call_traces.append(f"[ran {tool}]")
            # Drop any other types silently — the host already filtered to
            # the three we care about, but be defensive against schema drift.

        # Flush any trailing tool_call traces (no agent message followed) so
        # the LLM still sees that something ran on the last turn.
        if pending_call_traces:
            await self.store.append_event(
                {
                    "type": "stream",
                    "agent": "exploration",
                    "text": "\n".join(pending_call_traces),
                },
                publish_live=False,
            )
        # Mark a turn boundary so load_chat_history collapses cleanly.
        await self.store.append_event({"type": "done", "message": "rehydrate"}, publish_live=False)

        # If we just rehydrated a long history, generate a one-shot summary
        # to seed `history_summary`. pipeline._build_task_with_history reads
        # this and replaces the old-turns block with the summary, keeping
        # the prompt small after long resumes. Only worth a model call when
        # there's enough material to summarize.
        if len([m for m in messages if isinstance(m, dict) and m.get("type") in ("user", "agent")]) >= 5:
            try:
                await self._generate_resume_summary(messages)
            except Exception as e:
                logger.warning("[relay:%s] resume summary skipped: %s", self.session_id, e)

    async def _generate_resume_summary(self, messages: list) -> None:
        """One-shot LLM compaction of the resumed transcript → history_summary.

        Routes through LLM + pick_infra_model so BYOK-only users hit their
        own key (Anthropic Haiku fallback) and the call is logged via the
        normal usage pipeline. Stored on session.state so the next pipeline
        turn picks it up via _build_task_with_history's `summary` branch.
        """
        # Render the transcript as plain text for the summarizer.
        lines: list[str] = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            t = m.get("type")
            if t == "user":
                lines.append(f"USER: {str(m.get('text', ''))[:600]}")
            elif t == "agent":
                lines.append(f"ASSISTANT: {str(m.get('text', ''))[:600]}")
            elif t == "tool_call":
                tool = str(m.get("tool", "tool"))
                preview = str(m.get("result_preview", ""))[:120]
                lines.append(f"[ran {tool}]" + (f" → {preview}" if preview else ""))
        if not lines:
            return
        body = "\n".join(lines[-80:])  # cap input tokens

        system = (
            "Summarize this prior research-agent conversation in 2-3 sentences. "
            "Capture: what the user is researching, what's already been searched/"
            "analyzed/decided, and any open questions. Be specific, no fluff."
        )

        try:
            from services.llm.client import LLM
            from core.byok_context import pick_infra_model
            model = pick_infra_model("gpt-5-nano")
            text = await LLM(model, timeout=15.0).complete(
                system=system,
                user=body,
                reasoning_effort="minimal",
                label="resume_summary",
            )
            text = (text or "").strip()
            if text:
                from core.session_store import pipeline_state_key, SESSION_TTL
                key = pipeline_state_key(self.session_id)
                raw = await self._redis.get(key)
                state = json.loads(raw) if raw else {}
                state["history_summary"] = text
                await self._redis.set(key, json.dumps(state), ex=SESSION_TTL)
                logger.info("[relay:%s] resume summary stored (%d chars)", self.session_id, len(text))
        except Exception as e:
            logger.warning("[relay:%s] resume summary call failed: %s", self.session_id, e)

    # ── Cleanup on disconnect ──

    async def cleanup(self, full: bool = False) -> None:
        logger.info("[relay:%s] Cleanup (full=%s)", self.session_id, full)
        await self._get_redis()
        assert self.store is not None
        await self.store.disconnect_client(full=full)
