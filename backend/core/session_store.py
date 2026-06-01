from __future__ import annotations

import json
from typing import Any

SESSION_TTL = 86400
CLIENT_SIDE_TOOLS = {
    "write_file", "read_file", "list_files", "grep_file",
    "bash", "run_code", "run_bfts", "bfts_stop", "bfts_query",
    "fetch_pdf",
}


def state_key(session_id: str) -> str:
    return f"session:{session_id}:state"


def pipeline_state_key(session_id: str) -> str:
    return f"session:{session_id}:pipeline_state"


def runtime_key(session_id: str) -> str:
    return f"session:{session_id}:runtime"


def buffer_key(session_id: str) -> str:
    return f"session:{session_id}:msg_buffer"


def active_key(session_id: str) -> str:
    return f"session:{session_id}:active"


def client_connected_key(session_id: str) -> str:
    return f"session:{session_id}:client_connected"


def obs_queue_key(session_id: str) -> str:
    return f"session:{session_id}:obs_queue"


def answer_queue_key(session_id: str) -> str:
    return f"session:{session_id}:answer_queue"


def permission_queue_key(session_id: str) -> str:
    return f"session:{session_id}:permission_queue"


def remembered_approvals_key(session_id: str) -> str:
    return f"session:{session_id}:remembered_approvals"


def job_key(session_id: str) -> str:
    return f"session:{session_id}:job_id"


def cancelled_key(session_id: str) -> str:
    return f"session:{session_id}:cancelled"


def instance_session_key(user_id: str, instance_id: str) -> str:
    return f"user:{user_id}:instance:{instance_id}:session"


def user_last_seen_key(user_id: str) -> str:
    """Per-user timestamp of last WS activity. Used by the dashboard to show
    the "Plugin active" pill. TTL-gated so it auto-expires."""
    return f"user:{user_id}:last_seen"


def user_sessions_key(user_id: str) -> str:
    """Sorted set of session IDs for a user. Score = creation unix timestamp."""
    return f"user:{user_id}:sessions"


def user_active_hosts_key(user_id: str) -> str:
    """Per-user sorted set of currently-active IDE hosts.

    Member = host name reported by the extension (vscode.env.appName, e.g.
    'Visual Studio Code', 'Cursor', 'Windsurf'). Score = unix timestamp of
    the last activity from that host. Multiple IDEs can be active at once;
    `get_user_active_hosts` filters by recency so silent hosts drop off.
    """
    return f"user:{user_id}:active_hosts"


# Threshold (seconds) below which a user is considered "active now" — tuned to
# slightly above the WS heartbeat interval (25s in session.py) so a single
# missed ping doesn't flip the indicator.
USER_LAST_SEEN_ACTIVE_WINDOW = 60
USER_LAST_SEEN_TTL = 600  # 10 minutes — key self-expires after extended absence


def default_runtime() -> dict[str, str]:
    return {
        "status": "connected",
        "current_agent": "",
        "pending_kind": "",
        "pending_question": "",
        "pending_tool": "",
        "pending_agent": "",
        "pending_args": "{}",
        "last_error": "",
        "mode": "auto",
        "plan": "",
        "title": "",
    }


class SyncSessionStore:
    def __init__(self, redis_client: Any, session_id: str) -> None:
        self.redis = redis_client
        self.session_id = session_id

    def load_pipeline_state(self) -> dict:
        saved = self.redis.get(pipeline_state_key(self.session_id))
        return json.loads(saved) if saved else {}

    def load_state_meta(self) -> dict:
        return self.redis.hgetall(state_key(self.session_id))

    def save_pipeline_state(self, state: dict) -> None:
        self.redis.set(
            pipeline_state_key(self.session_id),
            json.dumps(state),
            ex=SESSION_TTL,
        )

    def update_runtime(self, **fields: Any) -> None:
        clean_fields = {key: ("" if value is None else str(value)) for key, value in fields.items()}
        if not clean_fields:
            return
        pipe = self.redis.pipeline()
        pipe.hset(runtime_key(self.session_id), mapping=clean_fields)
        pipe.expire(runtime_key(self.session_id), SESSION_TTL)
        pipe.execute()

    def set_pending(
        self,
        *,
        kind: str = "",
        question: str = "",
        tool: str = "",
        agent: str = "",
        args: dict | None = None,
    ) -> None:
        self.update_runtime(
            pending_kind=kind,
            pending_question=question,
            pending_tool=tool,
            pending_agent=agent,
            pending_args=json.dumps(args or {}),
        )

    def clear_pending(self) -> None:
        self.set_pending()

    def append_event(self, msg: dict, publish_live: bool = True) -> None:
        # rpush the *clean* payload first (durable in buffer even if publish
        # fails). Then publish a *stamped* variant carrying `_buffer_index`
        # so `relay_from_pubsub` can skip pubsub messages whose slot has
        # already been delivered via replay_missed (kills the reconnect
        # double-delivery).
        base_payload = json.dumps(msg)
        pipe = self.redis.pipeline()
        pipe.rpush(buffer_key(self.session_id), base_payload)
        pipe.ltrim(buffer_key(self.session_id), -5000, -1)
        pipe.expire(buffer_key(self.session_id), SESSION_TTL)
        results = pipe.execute()
        # rpush returns the new length of the list; the buffer index of the
        # just-pushed message is (length - 1). We expose it 1-based (= length)
        # to match how the frontend's `last_index` counter accumulates.
        new_length = int(results[0]) if results else 0
        if publish_live and new_length > 0:
            stamped = dict(msg)
            stamped["_buffer_index"] = new_length
            self.redis.publish(
                f"channel:session:{self.session_id}",
                json.dumps(stamped),
            )

    def append_user_message(self, text: str, source: str) -> None:
        self.append_event({"type": "user_message", "text": text, "source": source}, publish_live=False)

    def load_chat_history(self, max_turns: int = 20) -> list[dict]:
        """Load recent conversation turns from msg_buffer for context.

        Returns list of {role: "user"|"assistant", content: str} dicts,
        most recent last. Only includes user messages and the agent's
        final user-visible answer per turn — not every `thought` chunk
        and not the full streamed running commentary.

        Why: a single research turn can emit tens of thousands of chars
        of `thought` + `stream` events. Concatenating all of them and
        replaying as the "assistant turn" on the NEXT user message
        floods the prompt with stale deliberation, drowning out the new
        user instruction. We keep only the tail of the last assistant
        segment per turn, capped per-turn, which preserves enough
        grounding for follow-ups without burying recency.
        """
        raw = self.redis.lrange(buffer_key(self.session_id), 0, -1)

        PER_TURN_CAP = 1200  # max chars of assistant text retained per turn

        turns: list[dict] = []
        # Buffer for the in-progress assistant turn. We collect stream/thought
        # chunks here and, on `done`, flush only the tail.
        pending_stream = ""   # `stream` events — user-facing answer chunks
        pending_thought = ""  # `thought` events — internal deliberation

        def _flush_assistant() -> None:
            nonlocal pending_stream, pending_thought
            # Prefer the streamed answer (what the user actually saw) over
            # raw thoughts. Fall back to thoughts only if no stream existed.
            text = pending_stream or pending_thought
            text = text.strip()
            pending_stream = ""
            pending_thought = ""
            if not text:
                return
            if len(text) > PER_TURN_CAP:
                text = "…" + text[-PER_TURN_CAP:].lstrip()
            if turns and turns[-1]["role"] == "assistant":
                # Same logical turn (no `done` separator yet) — merge tail.
                merged = (turns[-1]["content"] + " " + text).strip()
                if len(merged) > PER_TURN_CAP:
                    merged = "…" + merged[-PER_TURN_CAP:].lstrip()
                turns[-1]["content"] = merged
            else:
                turns.append({"role": "assistant", "content": text})

        for item in raw:
            try:
                msg = json.loads(item)
            except Exception:
                continue
            t = msg.get("type")
            if t == "user_message":
                # Boundary — flush any pending assistant content first.
                _flush_assistant()
                turns.append({"role": "user", "content": msg.get("text", "")})
            elif t == "stream" and msg.get("text"):
                # Skip informational streams (paper lists, work-done dumps)
                # flagged history_exclude — they flood the next turn's context.
                if msg.get("_history_exclude"):
                    continue
                pending_stream += msg["text"]
            elif t == "thought" and msg.get("text"):
                pending_thought += msg["text"]
            elif t == "done":
                _flush_assistant()

        # Trailing assistant content (no `done` yet) — still flush so the
        # most recent in-flight answer is visible.
        _flush_assistant()

        return turns[-max_turns:]

    def load_full_transcript(self, max_events: int = 500) -> list[dict]:
        """Load the complete per-session event trail from msg_buffer.

        Unlike load_chat_history, this preserves tool calls, tool results,
        agent handoffs, and action events in the order they happened. Used by
        the disk-history exporter so reopening a saved chat shows the same
        sequence the user saw live.

        Returns a list of dicts with a stable shape that the webview can
        render back into the chat pane without round-trips. Each entry has a
        `role` field ("user" | "assistant" | "system" | "tool") and whatever
        fields that role needs (text / tool / args / result / agent / etc.).
        """
        raw = self.redis.lrange(buffer_key(self.session_id), 0, -1)
        events: list[dict] = []
        # Collapse consecutive assistant stream/thought fragments so the
        # transcript isn't cluttered by the per-chunk stream events, but KEEP
        # tool calls/results inline between them.
        last = None  # last appended event (for stream coalescing)
        for item in raw:
            try:
                msg = json.loads(item)
            except Exception:
                continue
            t = msg.get("type")
            entry: dict | None = None
            if t == "user_message":
                entry = {"role": "user", "content": msg.get("text", "")}
            elif t in ("thought", "stream"):
                text = (msg.get("text") or "")
                if not text:
                    continue
                if last is not None and last.get("role") == "assistant":
                    last["content"] += text
                    continue
                entry = {"role": "assistant", "content": text, "agent": msg.get("agent", "")}
            elif t == "action":
                entry = {
                    "role": "tool",
                    "kind": "call",
                    "tool": msg.get("tool", ""),
                    "agent": msg.get("agent", ""),
                    "args": msg.get("args", {}),
                }
            elif t == "tool_call":
                entry = {
                    "role": "tool",
                    "kind": "call",
                    "tool": msg.get("tool", ""),
                    "agent": msg.get("agent", ""),
                    "args": msg.get("args", ""),
                }
            elif t == "tool_result":
                entry = {
                    "role": "tool",
                    "kind": "result",
                    "tool": msg.get("tool", ""),
                    "result": (msg.get("result") or "")[:4000],
                }
            elif t == "agent_switch":
                entry = {
                    "role": "system",
                    "kind": "agent_switch",
                    "agent": msg.get("agent", ""),
                    "description": msg.get("description", ""),
                }
            elif t == "draft_section":
                entry = {
                    "role": "assistant",
                    "kind": "draft_section",
                    "section_key": msg.get("section_key", ""),
                    "section_title": msg.get("section_title", ""),
                    "content": (msg.get("content") or "")[:8000],
                }
            elif t == "error":
                entry = {"role": "system", "kind": "error", "message": msg.get("message", "")}
            elif t in ("done", "user_message", "ping", "reconnected", "restore_start",
                       "restore_end", "session_snapshot", "chat_title", "permission_request"):
                # Control / UI-only frames — skip for the transcript.
                continue
            if entry:
                events.append(entry)
                last = entry
        # Return the tail so very long sessions don't bloat the on-disk file.
        return events[-max_events:]

    def is_client_connected(self) -> bool:
        return self.redis.exists(client_connected_key(self.session_id)) > 0

    def is_cancelled(self) -> bool:
        return self.redis.exists(cancelled_key(self.session_id)) > 0

    def get_mode(self) -> str:
        mode = self.redis.hget(runtime_key(self.session_id), "mode")
        return (mode or "auto") if isinstance(mode, str) else (mode.decode() if mode else "auto")

    def set_mode(self, mode: str) -> None:
        self.update_runtime(mode=mode)

    def get_plan(self) -> str:
        plan = self.redis.hget(runtime_key(self.session_id), "plan")
        return (plan or "") if isinstance(plan, str) else (plan.decode() if plan else "")

    def set_plan(self, plan_json: str) -> None:
        self.update_runtime(plan=plan_json)

    def get_title(self) -> str:
        title = self.redis.hget(runtime_key(self.session_id), "title")
        return (title or "") if isinstance(title, str) else (title.decode() if title else "")

    def set_title(self, title: str) -> None:
        self.update_runtime(title=title)

    def is_tool_remembered(self, tool_name: str) -> bool:
        return self.redis.sismember(remembered_approvals_key(self.session_id), tool_name) > 0

    def remember_tool(self, tool_name: str) -> None:
        pipe = self.redis.pipeline()
        pipe.sadd(remembered_approvals_key(self.session_id), tool_name)
        pipe.expire(remembered_approvals_key(self.session_id), SESSION_TTL)
        pipe.execute()


class AsyncSessionStore:
    def __init__(self, redis_client: Any, session_id: str) -> None:
        self.redis = redis_client
        self.session_id = session_id

    async def initialize_session(self, user: dict, workspace_path: str, workspace_summary: str) -> None:
        from datetime import datetime, timezone
        now_unix = datetime.now(timezone.utc).timestamp()
        await self.redis.hset(state_key(self.session_id), mapping={
            "user_id": user.get("user_id", ""),
            "email": user.get("email", ""),
            "plan": user.get("plan", "free"),
            "workspace_path": workspace_path,
            "workspace_summary": workspace_summary,
            "created_at": str(int(now_unix)),
        })
        await self.redis.expire(state_key(self.session_id), SESSION_TTL)
        # Register in the per-user sessions sorted set so the webapp can list chats.
        user_id = user.get("user_id", "")
        if user_id:
            skey = user_sessions_key(user_id)
            await self.redis.zadd(skey, {self.session_id: now_unix})
            await self.redis.expire(skey, SESSION_TTL * 30)  # keep 30 days
        await self.mark_client_connected()
        if not await self.redis.exists(runtime_key(self.session_id)):
            await self.redis.hset(runtime_key(self.session_id), mapping=default_runtime())
        await self.redis.expire(runtime_key(self.session_id), SESSION_TTL)

    async def mark_client_connected(self) -> None:
        await self.redis.set(client_connected_key(self.session_id), "1", ex=SESSION_TTL)

    async def touch_user_last_seen(self, user_id: str, host_app: str | None = None) -> None:
        """Refresh the per-user 'last active' timestamp used by the dashboard
        status pill. Called on WS connect, heartbeat, and incoming messages.

        If host_app is provided, also bump that host's score in the per-user
        active-hosts sorted set so the dashboard can list every IDE that is
        currently connected (e.g. 'Plugin active on VS Code, Cursor').
        """
        if not user_id:
            return
        from datetime import datetime, timezone, timedelta
        ist = timezone(timedelta(hours=5, minutes=30))
        now_iso = datetime.now(ist).isoformat(timespec="seconds")
        await self.redis.set(user_last_seen_key(user_id), now_iso, ex=USER_LAST_SEEN_TTL)
        if host_app:
            now_unix = datetime.now(timezone.utc).timestamp()
            hkey = user_active_hosts_key(user_id)
            await self.redis.zadd(hkey, {host_app: now_unix})
            await self.redis.expire(hkey, USER_LAST_SEEN_TTL)

    @staticmethod
    async def get_user_last_seen(redis_client, user_id: str) -> str | None:
        """Static because it has no session context — looked up by user."""
        if not user_id:
            return None
        val = await redis_client.get(user_last_seen_key(user_id))
        if val is None:
            return None
        return val if isinstance(val, str) else val.decode()

    @staticmethod
    async def get_user_active_hosts(redis_client, user_id: str, *, window_seconds: int) -> list[str]:
        """Return IDE hosts that have pinged within the last `window_seconds`.

        Trims out stale members in passing so the set doesn't grow unbounded
        when a host disappears without a clean disconnect.
        """
        if not user_id:
            return []
        from datetime import datetime, timezone
        now_unix = datetime.now(timezone.utc).timestamp()
        cutoff = now_unix - window_seconds
        hkey = user_active_hosts_key(user_id)
        # Drop stale entries first, then read what's left.
        await redis_client.zremrangebyscore(hkey, "-inf", f"({cutoff}")
        members = await redis_client.zrange(hkey, 0, -1)
        return [m if isinstance(m, str) else m.decode() for m in members]

    @staticmethod
    async def list_user_sessions(redis_client, user_id: str, *, limit: int = 50) -> list[dict]:
        """Return the most-recent `limit` sessions for a user, newest first.

        Each entry has: session_id, title, created_at (unix int), status,
        current_agent, pipeline_active (bool).
        """
        if not user_id:
            return []
        skey = user_sessions_key(user_id)
        # Newest first: zrevrange returns highest scores first.
        session_ids = await redis_client.zrevrange(skey, 0, limit - 1)
        result = []
        for sid_raw in session_ids:
            sid = sid_raw if isinstance(sid_raw, str) else sid_raw.decode()
            runtime_raw = await redis_client.hgetall(runtime_key(sid))
            if not runtime_raw:
                continue
            runtime = {
                (k if isinstance(k, str) else k.decode()): (v if isinstance(v, str) else v.decode())
                for k, v in runtime_raw.items()
            }
            state_raw = await redis_client.hgetall(state_key(sid))
            state = {
                (k if isinstance(k, str) else k.decode()): (v if isinstance(v, str) else v.decode())
                for k, v in (state_raw or {}).items()
            }
            result.append({
                "session_id": sid,
                "title": runtime.get("title", ""),
                "status": runtime.get("status", ""),
                "current_agent": runtime.get("current_agent", ""),
                "pipeline_active": runtime.get("status") in ("running", "connected"),
                "created_at": int(state.get("created_at", 0)),
            })
        return result

    async def set_workspace_meta(self, workspace_path: str | None = None, workspace_summary: str | None = None) -> None:
        mapping: dict[str, str] = {}
        if workspace_path is not None:
            mapping["workspace_path"] = workspace_path
        if workspace_summary is not None:
            mapping["workspace_summary"] = workspace_summary
        if mapping:
            await self.redis.hset(state_key(self.session_id), mapping=mapping)
            await self.redis.expire(state_key(self.session_id), SESSION_TTL)

    async def update_runtime(self, **fields: Any) -> None:
        clean_fields = {key: ("" if value is None else str(value)) for key, value in fields.items()}
        if not clean_fields:
            return
        await self.redis.hset(runtime_key(self.session_id), mapping=clean_fields)
        await self.redis.expire(runtime_key(self.session_id), SESSION_TTL)

    async def set_pending(
        self,
        *,
        kind: str = "",
        question: str = "",
        tool: str = "",
        agent: str = "",
        args: dict | None = None,
    ) -> None:
        await self.update_runtime(
            pending_kind=kind,
            pending_question=question,
            pending_tool=tool,
            pending_agent=agent,
            pending_args=json.dumps(args or {}),
        )

    async def clear_pending(self) -> None:
        await self.set_pending()

    async def append_event(self, msg: dict, publish_live: bool = True) -> None:
        """Async mirror of SyncSessionStore.append_event.

        Stamps the published copy with `_buffer_index` (1-based slot number)
        so the relay can drop pubsub messages whose buffer slot has already
        been delivered via replay_missed.
        """
        base_payload = json.dumps(msg)
        pipe = self.redis.pipeline()
        pipe.rpush(buffer_key(self.session_id), base_payload)
        pipe.ltrim(buffer_key(self.session_id), -5000, -1)
        pipe.expire(buffer_key(self.session_id), SESSION_TTL)
        results = await pipe.execute()
        new_length = int(results[0]) if results else 0
        if publish_live and new_length > 0:
            stamped = dict(msg)
            stamped["_buffer_index"] = new_length
            await self.redis.publish(
                f"channel:session:{self.session_id}",
                json.dumps(stamped),
            )

    async def append_user_message(self, text: str, source: str) -> None:
        await self.append_event(
            {"type": "user_message", "text": text, "source": source},
            publish_live=False,
        )

    async def has_buffered_history(self) -> bool:
        return await self.redis.exists(buffer_key(self.session_id)) > 0

    async def replay_history(self, ws: Any, last_index: int = 0) -> int:
        messages = await self.redis.lrange(buffer_key(self.session_id), last_index, -1)
        for msg in messages:
            await ws.send_text(msg)
        return last_index + len(messages)

    async def get_snapshot(self) -> dict:
        runtime = await self.redis.hgetall(runtime_key(self.session_id))
        history_count = await self.redis.llen(buffer_key(self.session_id))
        pipeline_active = await self.redis.exists(active_key(self.session_id)) > 0
        job_id = await self.redis.get(job_key(self.session_id))
        pending_kind = runtime.get("pending_kind", "")
        pending_input = None
        if pending_kind:
            pending_input = {
                "kind": pending_kind,
                "question": runtime.get("pending_question", ""),
                "tool": runtime.get("pending_tool", ""),
                "agent": runtime.get("pending_agent", ""),
                "args": json.loads(runtime.get("pending_args", "{}") or "{}"),
            }
        return {
            "type": "session_snapshot",
            "session_id": self.session_id,
            "status": runtime.get("status", "idle"),
            "current_agent": runtime.get("current_agent", ""),
            "pending_input": pending_input,
            "pipeline_active": pipeline_active,
            "history_count": history_count,
            "job_id": job_id or "",
            "last_error": runtime.get("last_error", ""),
            "mode": runtime.get("mode", "auto"),
            "title": runtime.get("title", ""),
        }

    async def is_pipeline_active(self) -> bool:
        return await self.redis.exists(active_key(self.session_id)) > 0

    async def get_active_job_id(self) -> str | None:
        return await self.redis.get(job_key(self.session_id))

    async def set_job_queued(self, job_id: str) -> None:
        await self.redis.set(job_key(self.session_id), job_id, ex=SESSION_TTL)
        await self.update_runtime(status="queued", job_id=job_id, last_error="")

    async def clear_job(self) -> None:
        await self.redis.delete(job_key(self.session_id))
        await self.redis.hdel(runtime_key(self.session_id), "job_id")

    async def bind_instance(self, user_id: str, instance_id: str) -> None:
        await self.redis.set(instance_session_key(user_id, instance_id), self.session_id, ex=SESSION_TTL)

    async def resolve_instance_session(self, user_id: str, instance_id: str) -> str | None:
        return await self.redis.get(instance_session_key(user_id, instance_id))

    async def set_cancelled(self) -> None:
        """Signal the running worker to stop."""
        await self.redis.set(cancelled_key(self.session_id), "1", ex=300)

    async def clear_cancelled(self) -> None:
        await self.redis.delete(cancelled_key(self.session_id))

    async def set_model_overrides(self, overrides: dict) -> None:
        """Merge per-agent model overrides into the persisted pipeline state.

        The agent loop (RedisSession.__init__ via load_pipeline_state) reads
        `state['model_overrides']` and applies the matching entry to each
        agent on init. Format: {agent_name: model_id} e.g. {"scoping": "gpt-5.5"}.
        Pass an empty dict / None to clear the overrides.
        """
        from core.session_store import pipeline_state_key  # local self-import safe
        key = pipeline_state_key(self.session_id)
        raw = await self.redis.get(key)
        try:
            current = json.loads(raw) if raw else {}
        except Exception:
            current = {}
        # Drop blanks so we don't pin non-existent models.
        clean: dict[str, str] = {}
        if isinstance(overrides, dict):
            for agent, model in overrides.items():
                m = (str(model) if model is not None else "").strip()
                a = (str(agent) if agent is not None else "").strip()
                if a and m:
                    clean[a] = m
        if clean:
            current["model_overrides"] = clean
        else:
            current.pop("model_overrides", None)
        await self.redis.set(key, json.dumps(current), ex=SESSION_TTL)

    async def push_observation(self, result: Any) -> None:
        if isinstance(result, dict):
            result = json.dumps(result)
        await self.redis.lpush(obs_queue_key(self.session_id), result)
        await self.update_runtime(status="running", last_error="")
        await self.clear_pending()

    async def push_answer(self, value: str) -> None:
        await self.redis.lpush(answer_queue_key(self.session_id), value)
        await self.update_runtime(status="running", last_error="")
        await self.clear_pending()

    async def push_permission_decision(self, decision_json: str) -> None:
        await self.redis.lpush(permission_queue_key(self.session_id), decision_json)
        await self.update_runtime(status="running", last_error="")
        await self.clear_pending()

    async def set_mode(self, mode: str) -> None:
        await self.update_runtime(mode=mode)

    async def remember_tool(self, tool_name: str) -> None:
        await self.redis.sadd(remembered_approvals_key(self.session_id), tool_name)
        await self.redis.expire(remembered_approvals_key(self.session_id), SESSION_TTL)

    async def disconnect_client(self, full: bool = False) -> None:
        await self.redis.delete(client_connected_key(self.session_id))
        if full:
            await self.redis.delete(
                state_key(self.session_id),
                pipeline_state_key(self.session_id),
                obs_queue_key(self.session_id),
                answer_queue_key(self.session_id),
                permission_queue_key(self.session_id),
                remembered_approvals_key(self.session_id),
                active_key(self.session_id),
                client_connected_key(self.session_id),
                buffer_key(self.session_id),
                runtime_key(self.session_id),
                job_key(self.session_id),
            )
