"""
jobs/pipeline_job.py — RQ job entry point for running agent pipelines.

RQ workers are sync, so we create a fresh event loop and run the async
pipeline inside it. The RedisSession handles all communication via Redis.
"""
from __future__ import annotations

import asyncio

from core.config import apply_env
from core.session_store import SyncSessionStore, active_key, runtime_key


def run_pipeline_job(session_id: str, message: str, user: dict) -> None:
    """Sync entry point called by RQ worker."""
    apply_env()

    from core.session import RedisSession
    from core.redis_client import get_redis_sync
    from services.pipeline import run_pipeline

    r = get_redis_sync()
    store = SyncSessionStore(r, session_id)
    # Note: active flag is already set by websocket.py when job is enqueued
    # to avoid race conditions. We just refresh the TTL here.
    r.expire(active_key(session_id), 86400)
    store.update_runtime(status="running", last_error="")

    session = RedisSession(session_id=session_id, user=user)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(run_pipeline(session, message))
    except Exception as e:
        # Publish error to client
        import json
        r.publish(
            f"channel:session:{session_id}",
            json.dumps({"type": "error", "message": f"Pipeline failed: {e}"}),
        )
    finally:
        r.delete(active_key(session_id))
        r.hdel(runtime_key(session_id), "job_id")
        session.save_state()
        loop.close()
