"""
routes/health.py — Simple health-check endpoint.
"""
from fastapi import APIRouter
from rq import Queue
from redis import Redis

from core.config import get_settings

router = APIRouter()


@router.get("/health")
def health():
    try:
        conn = Redis.from_url(get_settings().redis_url)
        conn.ping()
        q = Queue("noteweave", connection=conn)
        return {
            "status": "ok",
            "redis": "connected",
            "queued_jobs": q.count,
        }
    except Exception as e:
        return {"status": "degraded", "redis": str(e)}
