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
import logging
import traceback

from core.config import apply_env
from core.session_store import SyncSessionStore, active_key, runtime_key

logger = logging.getLogger(__name__)


def run_pipeline_job(session_id: str, message: str, user: dict) -> None:
    """Sync entry point called by RQ worker."""
    apply_env()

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
        logger.info("[job:%s] Pipeline starting", session_id)
        loop.run_until_complete(run_pipeline(session, message))
        logger.info("[job:%s] Pipeline completed", session_id)
    except Exception as e:
        tb = traceback.format_exc()
        logger.error("[job:%s] Pipeline failed: %s\n%s", session_id, e, tb)
        # Also print to stdout so it shows in worker process output
        print(f"[job:{session_id}] PIPELINE FAILED: {e}\n{tb}", flush=True)
        # Persist error to Redis buffer so it survives WS drops and is
        # replayed on reconnect. append_event writes to msg_buffer first
        # (reliable), then publishes to the live channel (best-effort).
        try:
            store.append_event(
                {"type": "error", "message": f"Pipeline failed: {e}"},
                publish_live=True,
            )
        except Exception as buf_exc:
            logger.error("[job:%s] Failed to persist error to buffer: %s", session_id, buf_exc)
    finally:
        r.delete(active_key(session_id))
        r.hdel(runtime_key(session_id), "job_id")
        session.save_state()
        loop.close()
        logger.info("[job:%s] Job done — active key deleted", session_id)
