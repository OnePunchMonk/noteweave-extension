"""
core/quota.py — credit + token quota enforcement.

The new billing model (migration 010) splits a user's monthly allowance
into three orthogonal buckets:

  * tokens          — LLM token budget (i+o combined)
  * analyses        — deep-analysis (E3) credits
  * web_searches    — Tavily calls (NOT paperclip)

Plus a 14-day trial clock (trial_ends_at) on Free users. Hitting ANY
cap → user must upgrade or enable PAYG. admin_override=True bypasses
all gates (internal team, design partners).

Two entry points:

  await assert_can_call_llm(user_id)       # before any LLM call
  await assert_can_run_analysis(user_id)   # before kicking E3
  await assert_can_web_search(user_id)     # before each Tavily call

All three raise QuotaExceeded with a structured `reason` the route
handlers convert to an HTTP 402 (Payment Required) with upsell copy.

Also exposes increment helpers used by the meter wiring:

  await increment_analyses(user_id)
  await increment_web_searches(user_id)

Tokens are still incremented by the existing `record_llm_usage`
machinery in services/llm/usage.py — no change there.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from core.database import get_pool

logger = logging.getLogger(__name__)


class QuotaExceeded(Exception):
    """Raised when a user hits any of the three caps or their trial ends.

    `reason` is one of: tokens, analyses, web_searches, trial_expired.
    `plan` is the user's current plan string. Both surface in the upsell
    error response.
    """

    def __init__(self, reason: str, plan: str, message: str | None = None) -> None:
        self.reason = reason
        self.plan = plan
        super().__init__(message or f"{reason} quota exceeded on plan={plan}")


@dataclass
class QuotaSnapshot:
    plan: str
    admin_override: bool
    sub_status: str
    trial_ends_at: datetime | None
    tokens_used: int
    tokens_limit: int
    analyses_used: int
    analyses_limit: int
    web_searches_used: int
    web_searches_limit: int
    payg_enabled: bool

    @property
    def trial_expired(self) -> bool:
        if self.sub_status != "trialing" or self.trial_ends_at is None:
            return False
        return datetime.now(timezone.utc) >= self.trial_ends_at


async def get_quota_snapshot(user_id: str) -> QuotaSnapshot | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT plan, admin_override, sub_status, trial_ends_at,
                      COALESCE(tokens_used, 0)        AS tokens_used,
                      COALESCE(tokens_limit, 0)       AS tokens_limit,
                      COALESCE(analyses_used, 0)      AS analyses_used,
                      COALESCE(analyses_limit, 0)     AS analyses_limit,
                      COALESCE(web_searches_used, 0)  AS web_searches_used,
                      COALESCE(web_searches_limit, 0) AS web_searches_limit,
                      COALESCE(payg_enabled, false)   AS payg_enabled
               FROM users
               WHERE id = $1""",
            uuid.UUID(user_id),
        )
    if row is None:
        return None
    return QuotaSnapshot(**dict(row))


# ── Gates ────────────────────────────────────────────────────────────────

async def _gate(user_id: str, bucket: str) -> None:
    snap = await get_quota_snapshot(user_id)
    if snap is None:
        # Unknown user — fail closed.
        raise QuotaExceeded(reason="unknown_user", plan="none")
    if snap.admin_override:
        return  # internal / design partner / legacy plan — never gated
    if snap.payg_enabled:
        return  # PAYG users always pass; overage gets billed separately
    if snap.trial_expired:
        raise QuotaExceeded(
            reason="trial_expired",
            plan=snap.plan,
            message="Your 14-day trial has ended. Upgrade or enable pay-as-you-go.",
        )
    if bucket == "tokens" and snap.tokens_used >= snap.tokens_limit:
        raise QuotaExceeded(reason="tokens", plan=snap.plan)
    if bucket == "analyses" and snap.analyses_used >= snap.analyses_limit:
        raise QuotaExceeded(reason="analyses", plan=snap.plan)
    if bucket == "web_searches" and snap.web_searches_used >= snap.web_searches_limit:
        raise QuotaExceeded(reason="web_searches", plan=snap.plan)


async def assert_can_call_llm(user_id: str) -> None:
    await _gate(user_id, "tokens")


async def assert_can_run_analysis(user_id: str) -> None:
    await _gate(user_id, "analyses")


async def assert_can_web_search(user_id: str) -> None:
    await _gate(user_id, "web_searches")


# ── Increments ──────────────────────────────────────────────────────────

async def increment_analyses(user_id: str, n: int = 1) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET analyses_used = analyses_used + $2 WHERE id = $1",
            uuid.UUID(user_id), n,
        )


async def increment_web_searches(user_id: str, n: int = 1) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET web_searches_used = web_searches_used + $2 WHERE id = $1",
            uuid.UUID(user_id), n,
        )


# ── Sync variants for ContextVar-driven call sites ──────────────────────
#
# Tavily/E3 call sites today are sync (subprocess curl, run_in_executor).
# These wrappers hop to a thread-safe psycopg2 connection so we don't
# block on an event loop we may or may not be inside.

def check_web_search_allowed_sync(user_id: str) -> bool:
    """Sync allowance check for the Tavily call site.

    Returns False if the user is over their web_searches_limit, their
    trial has expired, OR an internal error occurs while reading the
    row (fail-open so a transient DB hiccup never strands a search).
    """
    import os
    try:
        import psycopg2
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            return True
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT admin_override, payg_enabled, sub_status, trial_ends_at,
                              COALESCE(web_searches_used, 0),
                              COALESCE(web_searches_limit, 0)
                       FROM users WHERE id = %s""",
                    (user_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                override, payg, status, ends_at, used, limit_ = row
                if override or payg:
                    return True
                if status == "trialing" and ends_at is not None:
                    if datetime.now(timezone.utc) >= ends_at:
                        return False
                return used < limit_
    except Exception:
        logger.exception("quota: web-search allowance check failed for %s", user_id)
        return True


def increment_web_searches_sync(user_id: str, n: int = 1) -> None:
    """Fire-and-forget increment from sync code (Tavily curl wrapper).

    Uses the same psycopg2 connection pattern as llm_call_log.py so we
    don't depend on the async pool being reachable from arbitrary
    threads.
    """
    import os
    try:
        import psycopg2
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            return
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET web_searches_used = web_searches_used + %s WHERE id = %s",
                    (n, user_id),
                )
            conn.commit()
    except Exception:
        logger.exception("quota: failed to increment web_searches for %s", user_id)


def increment_analyses_sync(user_id: str, n: int = 1) -> None:
    import os
    try:
        import psycopg2
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            return
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET analyses_used = analyses_used + %s WHERE id = %s",
                    (n, user_id),
                )
            conn.commit()
    except Exception:
        logger.exception("quota: failed to increment analyses for %s", user_id)
