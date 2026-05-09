"""
core/rate_limit.py — Redis-backed per-user sliding-window rate limiter.

Used by routes/research.py to prevent the research API from being hammered.
All limits are keyed by user_id so one user can't starve others.

Limits (per user):
    search_papers       20 / minute,  200 / hour
    fetch_paper_pdf     10 / minute,  100 / hour
    deep_analyze_paper   5 / minute,   50 / hour
    deep_analyze_batch   2 / minute,   20 / hour
    search_datasets     20 / minute,  200 / hour
    write_instructions   5 / minute,   30 / hour

Uses a simple Redis INCR + EXPIRE pattern (fixed window per minute/hour).
Good enough for our scale — no Lua script needed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import redis.asyncio as aioredis

from core.redis_client import get_redis


@dataclass
class RateWindow:
    limit: int
    window_seconds: int


# Per-endpoint limits: (minute_limit, hour_limit)
_LIMITS: dict[str, tuple[RateWindow, RateWindow]] = {
    "search_papers":       (RateWindow(20,   60), RateWindow(200,  3600)),
    "fetch_paper_pdf":     (RateWindow(10,   60), RateWindow(100,  3600)),
    "download_paper":      (RateWindow(10,   60), RateWindow(100,  3600)),
    "deep_analyze_paper":  (RateWindow(5,    60), RateWindow(50,   3600)),
    "deep_analyze_batch":  (RateWindow(2,    60), RateWindow(20,   3600)),
    "search_datasets":     (RateWindow(20,   60), RateWindow(200,  3600)),
    "write_instructions":  (RateWindow(5,    60), RateWindow(30,   3600)),
    # Auth endpoints — keyed by IP since callers are unauthenticated.
    # Tighter than research endpoints because the cost of brute-force /
    # email-bombing is high.
    "auth_login":          (RateWindow(10,   60), RateWindow(60,   3600)),
    "auth_signup":         (RateWindow(5,    60), RateWindow(20,   3600)),
    "auth_resend_code":    (RateWindow(3,    60), RateWindow(10,   3600)),
    "auth_verify_email":   (RateWindow(10,   60), RateWindow(50,   3600)),
}


class RateLimitExceeded(Exception):
    def __init__(self, endpoint: str, window: str, limit: int, retry_after: int):
        self.endpoint = endpoint
        self.window = window
        self.limit = limit
        self.retry_after = retry_after
        super().__init__(
            f"Rate limit exceeded for {endpoint}: {limit} requests/{window}. "
            f"Retry after {retry_after}s."
        )


async def _check_window(
    r: aioredis.Redis,
    key: str,
    window: RateWindow,
    endpoint: str,
    label: str,
) -> None:
    """Increment counter and raise if limit exceeded. Sets TTL on first call."""
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, window.window_seconds)
    if count > window.limit:
        ttl = await r.ttl(key)
        raise RateLimitExceeded(
            endpoint=endpoint,
            window=label,
            limit=window.limit,
            retry_after=max(ttl, 1),
        )


async def check_rate_limit_by_ip(ip: str, endpoint: str) -> None:
    """Like check_rate_limit but keyed by client IP — for unauthenticated
    endpoints (login/signup/resend-code) where we have no user_id yet.
    Falls back to "unknown" when ip is empty so missing X-Forwarded-For
    headers can't bypass the limit; that bucket caps all such callers at
    a shared budget.
    """
    return await check_rate_limit(f"ip:{ip or 'unknown'}", endpoint)


async def check_rate_limit(user_id: str, endpoint: str) -> None:
    """
    Check both minute and hour windows for the given user + endpoint.
    Raises RateLimitExceeded if either window is exhausted.
    Call this before enqueuing an RQ job.
    """
    windows = _LIMITS.get(endpoint)
    if windows is None:
        return  # unknown endpoint — don't block it

    r = await get_redis()
    minute_window, hour_window = windows

    # Use a short epoch-aligned bucket so windows reset predictably.
    # We don't import time at module level to avoid issues at import time.
    import time
    minute_bucket = int(time.time() // 60)
    hour_bucket = int(time.time() // 3600)

    minute_key = f"rl:{endpoint}:{user_id}:m:{minute_bucket}"
    hour_key = f"rl:{endpoint}:{user_id}:h:{hour_bucket}"

    await _check_window(r, minute_key, minute_window, endpoint, "minute")
    await _check_window(r, hour_key, hour_window, endpoint, "hour")
