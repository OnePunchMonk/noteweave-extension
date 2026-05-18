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
    user_email = user.get("email", "") if isinstance(user, dict) else ""
    user_plan = user.get("plan", "") if isinstance(user, dict) else ""
    bind_context(session_id=session_id, user_id=user_id)

    # Portkey trace context. Set here (worker process boundary, ContextVars
    # don't cross processes) so every OpenAI client created inside this job
    # gets x-portkey-trace-id + x-portkey-metadata attached on each call.
    # One chat session_id = one Portkey trace; user_id powers user filtering
    # in their dashboard; user_email is the human-readable label so the
    # dashboard doesn't show every user as their raw UUID.
    from core.portkey_context import set_trace
    set_trace(
        session_id, user_id,
        noteweave_session_id=session_id,
        user_email=user_email,
        user_plan=user_plan,
    )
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
        from services.llm.usage import set_user_context

        async def _run_with_usage_ctx():
            set_usage_context(session_id=session_id, runs_dir=Path("runs"))
            # Bind user_id so the LLM client's internal usage logger can
            # write to the `token_usage` Postgres table. Without this,
            # direct LLM callers (deep_analysis, chat_title, etc.) only
            # log to the JSONL trail and the user's dashboard underreports
            # token counts. See services/llm/usage.py::record_llm_usage.
            if user_id:
                set_user_context(user_id)
                # Bind the per-user training opt-out so every LLM call
                # in this task tree picks up the right Portkey header.
                # One-shot read from users.opt_out_training — if the
                # toggle changes mid-session it takes effect on the
                # next pipeline job, not the running one.
                try:
                    from core.portkey_context import set_opt_out_training
                    import psycopg2, os
                    dsn = os.environ.get("DATABASE_URL")
                    if dsn:
                        with psycopg2.connect(dsn) as _c:
                            with _c.cursor() as _cur:
                                _cur.execute(
                                    "SELECT COALESCE(opt_out_training, false) FROM users WHERE id = %s",
                                    (user_id,),
                                )
                                _row = _cur.fetchone()
                                if _row:
                                    set_opt_out_training(bool(_row[0]))
                except Exception:
                    pass  # never block pipeline on opt-out lookup
            # Load BYOK keys for this user and bind the ContextVar before
            # any agent / LLM call runs. ContextVars propagate to child
            # tasks via asyncio, so every downstream `_resolve_key()` sees
            # the user's keys when BYOK is active. When the user is on
            # platform keys (default), `load_for_user` returns a BYOKKeys
            # with use_platform=True and `_resolve_key` falls through to
            # os.environ as before.
            if user_id:
                try:
                    from core.byok_context import set_byok
                    from core.byok_store import load_for_user
                    byok = await load_for_user(user_id)
                    set_byok(byok)
                except Exception as bx:
                    log.warning("byok.load_failed", error=str(bx))
            await run_pipeline(session, message)

        loop.run_until_complete(_run_with_usage_ctx())
        log.info("pipeline.complete", duration_ms=int((time.monotonic() - started) * 1000))
    except Exception as e:
        tb = traceback.format_exc()
        # Distinguish BYOK errors so the user gets actionable UI guidance
        # instead of the generic "something went wrong" toast.
        from utils.llm_utils import (
            BYOKInvalidKeyError,
            BYOKMissingKeyError,
            _is_auth_error,
        )
        from core.byok_context import get_byok
        byok_event: dict | None = None
        if isinstance(e, BYOKInvalidKeyError):
            byok_event = {
                "type": "byok_invalid_key",
                "provider": e.provider,
                "message": str(e),
            }
        elif isinstance(e, BYOKMissingKeyError):
            byok_event = {
                "type": "byok_missing_key",
                "provider": e.provider,
                "message": str(e),
            }
        elif _is_auth_error(e):
            # Provider returned 401/403. If BYOK is on we know it's the user's
            # key; otherwise it's a server config bug and we leave the generic
            # error path to handle it.
            b = get_byok()
            if b is not None and b.is_active():
                # Best-effort provider attribution from the exception class.
                provider = "openai"
                name = type(e).__name__.lower()
                module = getattr(type(e), "__module__", "").lower()
                if "anthropic" in name or "anthropic" in module:
                    provider = "anthropic"
                byok_event = {
                    "type": "byok_invalid_key",
                    "provider": provider,
                    "message": (
                        f"Your {provider} key was rejected by the provider. "
                        f"Update it in Noteweave Settings or switch to platform keys."
                    ),
                }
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
            if byok_event is not None:
                store.append_event(byok_event, publish_live=True)
            store.append_event(
                {"type": "error", "message": (byok_event["message"] if byok_event else SAFE_USER_ERROR_MESSAGE)},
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
