"""
core/redis_client.py — Async + sync Redis connection pools.

- Async pool: used by FastAPI web process (WebSocketBridge)
- Sync pool:  used by RQ workers (RedisSession)
"""
from __future__ import annotations

import redis as redis_sync
import redis.asyncio as redis_async

from core.config import get_settings

_async_pool: redis_async.Redis | None = None
_sync_pool: redis_sync.Redis | None = None


async def get_redis() -> redis_async.Redis:
    """Async Redis client for the web process."""
    global _async_pool
    if _async_pool is None:
        url = get_settings().redis_url
        _async_pool = redis_async.from_url(url, decode_responses=True)
    return _async_pool


def get_redis_sync() -> redis_sync.Redis:
    """Sync Redis client for RQ workers."""
    global _sync_pool
    if _sync_pool is None:
        url = get_settings().redis_url
        _sync_pool = redis_sync.from_url(url, decode_responses=True)
    return _sync_pool
