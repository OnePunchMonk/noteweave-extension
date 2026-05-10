"""
jobs/compact_job.py — RQ job that runs `compact_history` for a session.

User-triggered: the websocket handler enqueues this when the user clicks
the context-meter ring. Runs in the same RQ worker pool as regular pipeline
jobs but doesn't invoke the agent loop — it only summarizes prior turns
into `session.state['history_summary']` and emits a fresh `context_usage`
event so the meter drops back.

Bounded job — typically 2-5 seconds (one gpt-5-nano summarization call).
WS handler caps the timeout at 120s.
"""
from __future__ import annotations

import asyncio
import time
import traceback

from core.config import apply_env
from core.logger import bind_context, clear_context, configure_logging, get_logger
from core.session_store import SyncSessionStore, active_key

log = get_logger(__name__)


def run_compact_job(session_id: str, user: dict) -> None:
    """Sync RQ entry point. Spins up a fresh event loop, runs the async
    compaction, and emits a context_usage event so the UI ring updates."""
    apply_env()
    configure_logging()

    user_id = user.get("user_id", "") if isinstance(user, dict) else ""
    bind_context(session_id=session_id, user_id=user_id)
    started = time.monotonic()
    log.info("compact.start")

    from core.session import RedisSession
    from core.redis_client import get_redis_sync
    from utils.compaction import compact_history
    from utils.llm_utils import effective_context_limit_for_model, GENERAL_MODEL

    r = get_redis_sync()
    store = SyncSessionStore(r, session_id)

    # Refresh active flag TTL (set by websocket.py before enqueue).
    r.expire(active_key(session_id), 86400)

    session = RedisSession(session_id=session_id, user=user)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        # Tell the user something is happening — the front-end already
        # flipped the ring to "compacting" optimistically, but a stream
        # event provides a hard signal that the backend received the click.
        loop.run_until_complete(session.send_stream(
            "system", "\nCompacting older turns into a summary…\n",
        ))

        summary = loop.run_until_complete(compact_history(session))

        if summary:
            # Emit a fresh context_usage event so the ring drops back to
            # an estimated post-compaction value. Without this the ring
            # would stay pegged at the pre-compaction percent until the
            # next real LLM call updates it.
            limit = effective_context_limit_for_model(GENERAL_MODEL)
            est_used = max(2_000, len(summary) // 4 + 4_000)
            loop.run_until_complete(session.send_context_usage(
                tokens_used=est_used, tokens_limit=limit, compacting=False,
            ))
            loop.run_until_complete(session.send_stream(
                "system",
                f"Compacted into a {len(summary)}-char summary. "
                f"The next message will use the shorter prompt.\n",
            ))
            log.info("compact.done", summary_chars=len(summary),
                     duration_ms=int((time.monotonic() - started) * 1000))
        else:
            # compact_history returns None when there's nothing to compact
            # (chat is too short) or the summarizer LLM failed. Either way,
            # tell the UI to drop the "compacting" pulse.
            loop.run_until_complete(session.send_stream(
                "system",
                "Nothing to compact yet — the chat is still short.\n",
            ))
            # Re-emit the previous usage so the ring un-pulses.
            limit = effective_context_limit_for_model(GENERAL_MODEL)
            prior_used = int(session.state.get("history_summary_at_tokens", 0) or 0)
            loop.run_until_complete(session.send_context_usage(
                tokens_used=prior_used, tokens_limit=limit, compacting=False,
            ))
            log.info("compact.noop")

    except Exception as e:
        tb = traceback.format_exc()
        log.error(
            "compact.failed",
            error_type=type(e).__name__,
            error=str(e),
            traceback=tb,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        # Same safety policy as the pipeline path — never leak exception
        # text to the user. The traceback is in the structured log above.
        try:
            from services.pipeline import SAFE_USER_ERROR_MESSAGE
            store.append_event(
                {"type": "stream", "agent": "system",
                 "text": f"\n{SAFE_USER_ERROR_MESSAGE}\n"},
                publish_live=True,
            )
        except Exception:
            pass
    finally:
        session.save_state()
        loop.close()
        log.info("compact.end",
                 duration_ms=int((time.monotonic() - started) * 1000))
        clear_context()
