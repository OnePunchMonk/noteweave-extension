"""
services/pipeline.py — Runs the agent pipeline for a session.

Routes:
  - auto (no prefix) → LeadAgent handles everything (clarify + spawn sub-agents)
  - [DIRECT:agent_name] prefix → run a specific agent directly (power users)

LeadAgent replaces the old Orchestrator + Scoping + monolithic Exploration
chain with a single entry-point that fans out parallel sub-agents internally.
"""
from __future__ import annotations

import asyncio
import re
import traceback

from core.logger import get_logger
from core.session import BaseSession as Session
from services.agents.lead import LeadAgent

log = get_logger(__name__)

SAFE_USER_ERROR_MESSAGE = (
    "There was an error on our side. Please contact "
    "contact@noteweave.io or yashwardhan@resxiv.com with a screenshot."
)

# [DIRECT:agent] bypass still supported for power users / debugging.
# "scoping" and "exploration" kept for backward compat with old extension
# state that may still have target_agent set to those values.
_DIRECT_AGENT_NAMES = frozenset({
    "lead", "scoping", "exploration", "execution", "smart_coding"
})


def _make_direct_agent(name: str, session: Session):
    # "lead" / "scoping" / "exploration" all map to LeadAgent —
    # scoping and exploration are kept as aliases so old extension
    # state ([DIRECT:exploration] or [DIRECT:scoping] deep links) still work.
    if name in ("lead", "scoping", "exploration"):
        return LeadAgent(session)
    if name == "execution":
        from services.agents.execution import ExecutionAgent
        return ExecutionAgent(session)
    if name == "smart_coding":
        from services.agents.smart_coding import SmartCodingAgent
        return SmartCodingAgent(session)
    raise KeyError(name)


async def _emit_suggested_actions(session: Session) -> None:
    """Emit file-shortcut CTA buttons after the pipeline finishes a turn.

    These are NOT "next steps" — they're quick-access buttons for the
    artifacts the agent just produced this turn. Click → host opens the
    file in VS Code via the existing open_file handler.

    Ordered by usefulness (highest-value artifact first), capped at 6
    so the row stays scannable. The cap is intentionally higher than
    earlier so a per-paper download/analysis turn surfaces one button
    per paper.
    """
    state = session.state
    actions: list[dict] = []

    # Build a slug→title map once so PDF / analysis labels show paper
    # titles instead of "240607822". paper_records is populated by
    # write_instructions; found_papers has every searched paper with
    # arxiv_id/title. Fall back to slug if nothing maps.
    slug_to_title: dict[str, str] = {}
    paper_records = state.get("paper_records") or []
    if isinstance(paper_records, list):
        for rec in paper_records:
            if isinstance(rec, dict):
                s = (rec.get("slug") or "").strip()
                t = (rec.get("title") or "").strip()
                if s and t:
                    slug_to_title[s] = t
    # Cover papers downloaded this turn but not yet in paper_records.
    # `paper_texts` is keyed by slug; titles aren't there, so we cross-
    # reference found_papers (whose arxiv_id squashed to digits matches
    # the slug — see _slug() in exploration_tools.py).
    found_papers = state.get("found_papers") or []
    if isinstance(found_papers, list):
        for fp in found_papers:
            if not isinstance(fp, dict):
                continue
            aid = (fp.get("arxiv_id") or "").replace(".", "").replace("/", "").lower()
            title = (fp.get("title") or "").strip()
            if aid and title and aid not in slug_to_title:
                slug_to_title[aid] = title

    def _label_for_slug(slug: str, prefix: str, fallback: str, max_chars: int = 50) -> str:
        # Prefer a resolved human title. NEVER fall back to the raw slug —
        # slug names like `alignui_a_method_2401_12345` read as gibberish.
        # When no title resolves, use the generic `fallback` label.
        title = slug_to_title.get(slug, "").strip()
        if title:
            short = title if len(title) <= max_chars else title[: max_chars - 1] + "…"
            return f"{prefix} {short}"
        return fallback

    # 1. instructions.md — the master plan, always top
    if state.get("instructions_md"):
        actions.append({
            "label": "View the experimental plan",
            "path": ".noteweave/instructions.md",
            "hint": "Master experimental plan",
        })

    # 2. Exploration summary — the agent's per-turn overview. Placed
    #    HIGH (above per-paper buttons) so a 5-PDF turn can't push it
    #    off the cap. Always written by exploration's _save_stage_context.
    if state.get("papers") or state.get("found_papers") or state.get("analyses"):
        actions.append({
            "label": "Open report",
            "path": ".noteweave/context_exploration.md",
            "hint": "Exploration summary for this turn",
        })

    # 3. papers_found.md — full list with abstracts. Useful even when
    #    analyses ran (lets the user pick more papers to dig into).
    if state.get("papers") or state.get("found_papers"):
        actions.append({
            "label": "View all papers",
            "path": ".noteweave/papers_found.md",
            "hint": "Full list of papers from this search (with abstracts)",
        })

    # 4. Per-paper analyses (one button per paper). Analysis is the
    #    richest artifact per paper, so it gets the entry.
    analyses = state.get("analyses") or {}
    analysed_slugs: set[str] = set()
    if isinstance(analyses, dict) and analyses:
        for slug in analyses.keys():
            analysed_slugs.add(slug)
            actions.append({
                "label": _label_for_slug(slug, "Read analysis:", "Read the paper analysis"),
                "path": f".noteweave/papers/{slug}/analysis.md",
                "hint": "Deep E3 critique for this paper",
            })

    # 5. PDFs downloaded this turn — one button per paper, EXCEPT when
    #    we already added an analysis button for the same slug (analysis
    #    is the better entry; user can open the PDF from its sibling
    #    folder in the file tree).
    paper_texts = state.get("paper_texts") or {}
    if isinstance(paper_texts, dict):
        for slug in paper_texts.keys():
            if slug in analysed_slugs:
                continue
            actions.append({
                "label": _label_for_slug(slug, "Open paper:", "Open the downloaded paper"),
                "path": f".noteweave/papers/{slug}/paper.pdf",
                "hint": "Downloaded paper PDF",
            })

    # Dedupe by path (defensive — multiple state-keys can point at the
    # same artifact) and cap. 8 fits a typical thorough turn (instructions
    # + summary + papers_found + 5 per-paper buttons) without pushing
    # the overview entries off.
    seen_paths: set[str] = set()
    deduped: list[dict] = []
    for a in actions:
        p = a.get("path", "")
        if p in seen_paths:
            continue
        seen_paths.add(p)
        deduped.append(a)
    deduped = deduped[:8]
    if not deduped:
        return
    await session.send_suggested_actions("pipeline", deduped)


def _build_history_context(session: Session, message: str) -> dict:
    """Return the context bundle agent loops consume to seed their messages.

    The shape is:
      - "current_message":  user's literal current message (unchanged, high priority)
      - "prior_turns":      list[{role, content}] of last KEEP_RECENT_TURNS turns
      - "summary":          compaction summary (may be "")
      - "original_problem": pinned user goal from the very first turn

    `compact_history` should have been awaited before this is called, so
    the summary and original_problem are already current.

    The agent loops (`_run_openai`, `_run_anthropic`) inject these into
    the `messages` list. Prior turns become real user/assistant pairs;
    summary + original_problem ride along as system notes prepended
    before the recent turns.
    """
    from utils.compaction import KEEP_RECENT_TURNS

    # Load a bit more than KEEP_RECENT_TURNS so we can correctly identify
    # and drop the current user message — but never seed prior_turns with
    # more than KEEP_RECENT_TURNS pairs (the rest is the summary's job).
    history = session.store.load_chat_history(max_turns=KEEP_RECENT_TURNS * 2 + 2)
    summary = (session.state.get("history_summary") or "").strip()
    original_problem = (session.state.get("original_problem") or "").strip()

    # Drop the current user message from the history tail — it's about to
    # be sent as the new turn, not as prior context.
    prior = history
    if history:
        last = history[-1]
        if last.get("role") == "user":
            last_content = (last.get("content") or "").strip()
            if last_content == message.strip():
                prior = history[:-1]

    # Cap at KEEP_RECENT_TURNS. Anything older is covered by `summary`.
    if len(prior) > KEEP_RECENT_TURNS:
        prior = prior[-KEEP_RECENT_TURNS:]

    # Truncate per-turn content. Recent turns keep more for grounding;
    # older kept turns get a harder cap.
    PER_TURN_CAP_RECENT = 1500
    PER_TURN_CAP_OLD = 600
    cleaned: list[dict] = []
    for i, turn in enumerate(prior):
        role = turn.get("role") or "user"
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        cap = PER_TURN_CAP_RECENT if i >= len(prior) - 2 else PER_TURN_CAP_OLD
        if len(content) > cap:
            content = content[:cap].rstrip() + "…"
        cleaned.append({"role": role, "content": content})

    return {
        "current_message": message,
        "prior_turns": cleaned,
        "summary": summary,
        "original_problem": original_problem,
    }


async def _migrate_session_paths(session: Session) -> None:
    """Once-per-session migration of global `.noteweave/*.md` files into
    the session-scoped subfolder `.noteweave/sessions/<session_id>/`.

    Per-session scoping is enforced in `Session.send_action` (path rewrite
    on every write/read), but migration of any pre-existing global file
    has to happen with no other client tool calls in flight — otherwise
    `wait_observation` would steal the agent's tool results. So we do
    the migration here at pipeline start, before the agent loop.

    Tracked in session.state['_paths_migrated'] so it only runs once per
    session lifetime, not per turn. Best-effort: any file that doesn't
    exist or fails to read is silently skipped.
    """
    if session.state.get("_paths_migrated"):
        return
    session.state["_paths_migrated"] = True
    try:
        session.save_state()
    except Exception:
        pass

    from utils.session_paths import (
        all_scoped_logical_paths_for_migration,
        session_scoped_path,
    )

    sid = getattr(session, "session_id", "")
    if not sid:
        return

    # Cheap pre-check: avoid the per-file read/write storm (which shows up as
    # "Wrote file" pills in the UI on the very first "hi") when migration is
    # unnecessary. Two cases skip the scan entirely:
    #   (a) No global .noteweave/context_*.md files exist at all — nothing
    #       to migrate from. Common for brand-new workspaces.
    #   (b) The session's scoped folder already has context_*.md files —
    #       migration ran previously, or the agent already wrote into the
    #       scoped folder this session. Either way, don't clobber it.
    async def _list(path: str) -> str:
        try:
            session._publish({
                "type": "action",
                "agent": "pipeline",
                "tool": "list_files",
                "args": {"path": path},
                "silent": True,
            })
            out = await session.wait_observation("list_files", timeout=4)
            return out if isinstance(out, str) else ""
        except Exception:
            return ""

    def _has_context_md(listing: str) -> bool:
        for line in listing.splitlines():
            name = line.strip().lstrip("-* ").strip()
            if name.startswith("context_") and name.endswith(".md"):
                return True
        return False

    global_listing = await _list(".noteweave")
    if not _has_context_md(global_listing):
        return
    scoped_listing = await _list(f".noteweave/sessions/{sid}")
    if _has_context_md(scoped_listing):
        return

    migrated_count = 0
    for logical in all_scoped_logical_paths_for_migration():
        scoped = session_scoped_path(logical, sid)
        if scoped == logical:
            continue
        # Bypass send_action's path-rewriter — we want to read the GLOBAL
        # file, not the scoped one. Direct _publish + wait_observation.
        try:
            session._publish({
                "type": "action",
                "agent": "pipeline",
                "tool": "read_file",
                "args": {"path": logical, "limit": 200000},
                "silent": True,
            })
        except Exception:
            continue
        try:
            existing = await session.wait_observation("read_file", timeout=4)
        except Exception:
            continue
        if not existing or not isinstance(existing, str):
            continue
        low = existing.lower()
        if any(s in low for s in ("(file not found)", "no such file", "error: read failed")):
            continue
        body = existing
        if body.startswith("Path: "):
            sep = body.find("\n---\n")
            if 0 < sep < 200:
                body = body[sep + 5:]
        if not body.strip():
            continue
        try:
            session._publish({
                "type": "action",
                "agent": "pipeline",
                "tool": "write_file",
                "args": {"path": scoped, "content": body},
                "silent": True,
            })
            migrated_count += 1
            log.info(
                "session_path.migrate",
                session_id=sid,
                logical=logical,
                scoped=scoped,
                chars=len(body),
            )
        except Exception:
            continue

    if migrated_count > 0:
        try:
            session._publish({
                "type": "system",
                "text": f"Restored {migrated_count} file{'s' if migrated_count != 1 else ''} from a previous chat into this session.",
            })
        except Exception:
            pass


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Migrate any existing global .noteweave/context_*.md files into
        # this session's scoped subfolder. One-time per session; subsequent
        # turns short-circuit via the `_paths_migrated` flag.
        try:
            await _migrate_session_paths(session)
        except Exception as e:
            log.warning("pipeline.session_path_migrate_failed", error=str(e))

        # Fire-and-forget compaction. The summary it produces lands in
        # session.state['history_summary'] and is read by the NEXT turn's
        # _build_history_context — paying the 5-10s LLM cost in the
        # background instead of blocking first-token latency on this turn.
        # The current turn uses whatever summary the previous turn left
        # behind (slightly stale, acceptable).
        try:
            from utils.compaction import compact_history, KEEP_RECENT_TURNS
            from utils.llm_utils import (
                effective_context_limit_for_model,
                GENERAL_MODEL,
                COMPACT_AT_FRACTION,
            )

            hist_for_count = session.store.load_chat_history(max_turns=100)
            turn_count = sum(1 for t in hist_for_count if t.get("role") == "user")
            will_compact = turn_count > KEEP_RECENT_TURNS
            ctx_limit = effective_context_limit_for_model(GENERAL_MODEL)

            if will_compact:
                try:
                    ramp = min(1.0, (turn_count / max(1, KEEP_RECENT_TURNS)) * COMPACT_AT_FRACTION)
                    await session.send_context_usage(
                        tokens_used=int(ramp * ctx_limit),
                        tokens_limit=ctx_limit,
                        compacting=True,
                    )
                except Exception:
                    pass

                async def _bg_compact():
                    try:
                        summary = await compact_history(session)
                        if summary:
                            estimate = max(2_000, len(summary) // 4 + 4_000)
                            try:
                                await session.send_context_usage(
                                    tokens_used=estimate,
                                    tokens_limit=ctx_limit,
                                    compacting=False,
                                )
                            except Exception:
                                pass
                    except Exception as e:
                        log.warning("pipeline.compact_bg_failed", error=str(e))

                asyncio.create_task(_bg_compact())
            else:
                # Still capture original_problem cheaply (no LLM call when
                # below threshold).
                try:
                    await compact_history(session)
                except Exception:
                    pass
        except Exception as compact_err:
            log.warning("pipeline.compact_failed", error=str(compact_err))

        # Check for [DIRECT:agent] prefix → skip orchestrator
        direct_match = re.match(r'^\[DIRECT:(\w+)\]\s*(.*)', first_message, re.DOTALL)

        if direct_match:
            agent_name = direct_match.group(1)
            task = direct_match.group(2).strip()
            history_ctx = _build_history_context(session, task)
            log.info("pipeline.route", mode="direct", agent=agent_name)

            if agent_name not in _DIRECT_AGENT_NAMES:
                # Defensive: old extension state can pin target_agent to agents
                # that no longer exist (planner/reviewer/etc). Fall back to
                # exploration rather than erroring — same policy as the
                # orchestrator's router.
                fallback = "exploration"
                if fallback not in _DIRECT_AGENT_NAMES:
                    log.error("pipeline.route.unknown_agent", requested=agent_name)
                    await session.send_error(SAFE_USER_ERROR_MESSAGE)
                    return
                log.warning(
                    "pipeline.route.fallback",
                    requested=agent_name,
                    fallback=fallback,
                )
                agent_name = fallback

            agent = _make_direct_agent(agent_name, session)
            result = await agent.run(task, context={
                "direct": True,
                "_history_turns": history_ctx["prior_turns"],
                "_history_summary": history_ctx["summary"],
                "_user_instruction": history_ctx["current_message"],
                "_original_problem": history_ctx["original_problem"],
            })

        else:
            # auto → orchestrator decides
            history_ctx = _build_history_context(session, first_message)
            # Stash the literal user message on session.state so the
            # orchestrator's `_route_to_agent` can forward it to specialists
            # (otherwise the specialist only sees the LLM's paraphrase).
            session.state["_last_user_message"] = first_message
            session.state["_last_user_message"] = first_message
            session.state.pop("_last_handoff_brief", None)

            lead = LeadAgent(session)
            log.info("pipeline.route", mode="lead", preview=first_message[:120])
            result = await lead.run(first_message, context={
                "_history_turns": history_ctx["prior_turns"],
                "_history_summary": history_ctx["summary"],
                "_user_instruction": history_ctx["current_message"],
                "_original_problem": history_ctx["original_problem"],
            })

        if result.error:
            # Log the real agent error for ops; show the user only the
            # safe canonical message (agent.error often contains LLM body
            # text or partial tool arguments — must not propagate).
            log.error("pipeline.agent_error", error=str(result.error)[:500])
            await session.send_error(SAFE_USER_ERROR_MESSAGE)
        else:
            # End-of-turn CTA batch removed — inline file-shortcut CTAs
            # (session.py::_maybe_emit_inline_file_cta) fire right after
            # each successful write, so the end-of-turn block was just
            # restating the same buttons one more time.
            await session.send_done("Complete.")

        # Flush transcript to Postgres so the webapp can reload messages
        # after Redis TTL expires. Fire-and-forget — never blocks the turn.
        asyncio.ensure_future(_flush_messages_to_db(session))

    except asyncio.CancelledError:
        pass
    except Exception as exc:
        tb = traceback.format_exc()
        log.error(
            "pipeline.exception",
            error_type=type(exc).__name__,
            error=str(exc),
            traceback=tb,
        )
        # Never leak the exception class or message — those have surfaced
        # prompt fragments, API keys, and LLM rejection messages in past
        # incidents. The traceback is in the log line above.
        await session.send_error(SAFE_USER_ERROR_MESSAGE)
        asyncio.ensure_future(_flush_messages_to_db(session))


async def _flush_messages_to_db(session: Session) -> None:
    """Persist the full msg_buffer transcript to the messages table.

    Runs after every pipeline turn (success or error). Uses INSERT … ON CONFLICT DO NOTHING
    so re-runs are safe — duplicate (session_id, seq) rows are silently skipped.
    """
    import json as _json
    try:
        from core.database import get_pool
        pool = await get_pool()

        # Look up the chat_id for this session
        chat_row = await pool.fetchrow(
            "SELECT id FROM chats WHERE session_id = $1",
            session.session_id,
        )
        if not chat_row:
            return
        chat_id = chat_row["id"]

        # Coalesce raw msg_buffer events into UI-renderable rows
        import redis as _redis_mod
        r = _redis_mod.Redis.from_url(
            __import__("os").environ.get("REDIS_URL", "redis://localhost:6379")
        )
        raw = r.lrange(f"session:{session.session_id}:msg_buffer", 0, -1)
        if not raw:
            return

        coalesced = []
        cur_assistant = None
        for item in raw:
            try:
                msg = _json.loads(item)
            except Exception:
                continue
            t = msg.get("type")
            if t == "user_message":
                if cur_assistant:
                    coalesced.append(cur_assistant)
                    cur_assistant = None
                coalesced.append({"role": "user", "content": msg.get("text", ""), "agent": None, "meta": {}})
            elif t == "stream":
                text = msg.get("text") or ""
                if not text:
                    continue
                if cur_assistant:
                    cur_assistant["content"] += text
                else:
                    cur_assistant = {"role": "assistant", "content": text, "agent": msg.get("agent", ""), "meta": {}}
            elif t == "agent_switch":
                if cur_assistant:
                    coalesced.append(cur_assistant)
                    cur_assistant = None
                coalesced.append({"role": "assistant", "content": "", "agent": msg.get("agent", ""), "meta": {"kind": "agent_switch", "agent": msg.get("agent", "")}})
            elif t == "tool_call":
                if cur_assistant:
                    coalesced.append(cur_assistant)
                    cur_assistant = None
                coalesced.append({"role": "assistant", "content": "", "agent": msg.get("agent", ""), "meta": {"kind": "call", "tool": msg.get("tool", ""), "args": msg.get("args", "")}})
            elif t == "done":
                if cur_assistant:
                    coalesced.append(cur_assistant)
                    cur_assistant = None
        if cur_assistant:
            coalesced.append(cur_assistant)

        rows = [
            (chat_id, session.session_id, e["role"], e.get("agent"), e["content"], _json.dumps(e["meta"]))
            for e in coalesced
            if e["content"].strip() or e["meta"]
        ]
        if not rows:
            return

        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM messages WHERE chat_id = $1", chat_id)
            await conn.executemany(
                "INSERT INTO messages (chat_id, session_id, role, agent, content, metadata) VALUES ($1,$2,$3,$4,$5,$6::jsonb)",
                rows,
            )
        log.info("pipeline.messages_flushed", session_id=session.session_id, count=len(rows))
    except Exception as e:
        log.warning("pipeline.messages_flush_failed", error=str(e))
