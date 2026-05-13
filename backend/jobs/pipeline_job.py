"""
jobs/pipeline_job.py — RQ job entry point for running agent pipelines.

RQ workers are sync, so we create a fresh event loop and run the async
pipeline inside it. The RedisSession handles all communication via Redis.

Contract: this process knows NOTHING about WebSockets. It publishes to Redis
and brpops from Redis. If the client is offline, it doesn't know and doesn't
care. Its only contract is Redis.
"""
from __future__ import annotations

import asyncio
import time
import traceback

from core.config import apply_env
from core.logger import bind_context, clear_context, configure_logging, get_logger
from core.session_store import SyncSessionStore, active_key, runtime_key

log = get_logger(__name__)


def run_pipeline_job(session_id: str, message: str, user: dict) -> None:
    """Sync entry point called by RQ worker."""
    apply_env()
    configure_logging()

    user_id = user.get("user_id", "") if isinstance(user, dict) else ""
    bind_context(session_id=session_id, user_id=user_id)

    # Portkey trace context. Set here (worker process boundary, ContextVars
    # don't cross processes) so every OpenAI client created inside this job
    # gets x-portkey-trace-id + x-portkey-metadata attached on each call.
    # One chat session_id = one Portkey trace; user_id powers user filtering
    # in their dashboard; noteweave_session_id stays as a metadata field for
    # the rare case a Portkey trace gets split.
    from core.portkey_context import set_trace
    set_trace(session_id, user_id, noteweave_session_id=session_id)
    started = time.monotonic()
    log.info("session.start", message_preview=message[:120])

    from core.session import RedisSession
    from core.redis_client import get_redis_sync
    from services.pipeline import run_pipeline

    r = get_redis_sync()
    store = SyncSessionStore(r, session_id)

    # Refresh active flag TTL (set by websocket.py before enqueue)
    r.expire(active_key(session_id), 86400)
    store.update_runtime(status="running", last_error="")

    session = RedisSession(session_id=session_id, user=user)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        log.info("pipeline.start")

        # Activate per-call LLM token logging for THIS pipeline run. Every
        # downstream LLM call (agent ReACT loops, fusion rerank, chat title,
        # E3 critic, etc.) reads the ContextVar set inside this coroutine
        # and appends one line to runs/<session_id>/llm_usage.jsonl with
        # {provider, model, label, prompt_tokens, completion_tokens,
        # total_tokens, elapsed_s}. ContextVars propagate to child tasks /
        # asyncio.gather siblings automatically, so concurrent E3 reviews
        # all log under the same session.
        from pathlib import Path
        from services.llm import set_usage_context

        async def _run_with_usage_ctx():
            set_usage_context(session_id=session_id, runs_dir=Path("runs"))
            await run_pipeline(session, message)

        loop.run_until_complete(_run_with_usage_ctx())
        log.info("pipeline.complete", duration_ms=int((time.monotonic() - started) * 1000))
    except Exception as e:
        tb = traceback.format_exc()
        log.error(
            "pipeline.failed",
            error_type=type(e).__name__,
            error=str(e),
            traceback=tb,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        # Persist error to Redis buffer so it survives WS drops and is
        # replayed on reconnect. append_event writes to msg_buffer first
        # (reliable), then publishes to the live channel (best-effort).
        # NEVER include the exception text in the user-facing message —
        # it's been a source of prompt-fragment / key leaks. Real details
        # are in the structured log line above.
        from services.pipeline import SAFE_USER_ERROR_MESSAGE
        try:
            store.append_event(
                {"type": "error", "message": SAFE_USER_ERROR_MESSAGE},
                publish_live=True,
            )
        except Exception as buf_exc:
            log.error("pipeline.error_buffer_failed", error=str(buf_exc))
    finally:
        r.delete(active_key(session_id))
        r.hdel(runtime_key(session_id), "job_id")
        session.save_state()
        loop.close()
        log.info("session.end", duration_ms=int((time.monotonic() - started) * 1000))
        clear_context()
