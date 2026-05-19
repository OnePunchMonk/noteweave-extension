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
        # `trial_expired` sub_status: set by the nightly sweep once the
        # clock has passed. Treated identically here so we don't have to
        # care whether the sweep has run yet.
        if self.sub_status == "trial_expired":
            return True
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
                if status == "trial_expired":
                    return False
                if status == "trialing" and ends_at is not None:
                    if datetime.now(timezone.utc) >= ends_at:
                        return False
                return used < limit_
    except Exception:
        logger.exception("quota: web-search allowance check failed for %s", user_id)
        return True


def _increment_with_payg(
    user_id: str, n: int, *, used_col: str, limit_col: str, kind: str,
) -> None:
    """Shared body for increment_web_searches_sync + increment_analyses_sync.

    Does two things in one transaction:
      1. UPDATE users SET <used_col> = <used_col> + n  (always — usage
         is tracked even on Free).
      2. If user has payg_enabled=true AND new used > limit, insert one
         payg_charges row per overage unit. Hard-cap stops insertion
         once the user has burned hard_cap_mult × limit total.

    PAYG insert is best-effort — if the catalog lookup throws or the
    pricing helper returns None, we still increment the usage column.
    Caller (the tool wrapper) treats the action as "happened" regardless.
    """
    import os
    try:
        import psycopg2
    except Exception:
        return
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        return
    try:
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                # Atomic: increment + read new state in one statement so
                # we know exactly how many units fell into overage. Also
                # grab country to pick invoicing currency.
                cur.execute(
                    f"""UPDATE users
                        SET {used_col} = {used_col} + %s
                        WHERE id = %s
                        RETURNING plan, payg_enabled, admin_override,
                                  {used_col} AS new_used,
                                  {limit_col} AS limit_,
                                  COALESCE(billing_country, country) AS country""",
                    (n, user_id),
                )
                row = cur.fetchone()
                if not row:
                    conn.commit()
                    return
                plan, payg, override, new_used, limit_, country = row
                if override or not payg:
                    conn.commit()
                    return
                if limit_ is None or limit_ >= 2_000_000_000:
                    conn.commit()
                    return  # legacy unlimited tiers; no PAYG math
                # Number of units in this increment that crossed into
                # overage. Could be 0 (still under limit), all of n (was
                # already over before this call), or somewhere in between.
                old_used = new_used - n
                overage_units = max(0, new_used - max(old_used, limit_))
                if overage_units <= 0:
                    conn.commit()
                    return
                # Lazy import — quota.py shouldn't depend on routes/ at
                # module load; circular-import risk otherwise.
                from routes.billing import (
                    payg_unit_price_usd,
                    billing_currency_for_country,
                    USD_TO_INR_FALLBACK,
                )
                currency = billing_currency_for_country(country)
                rows_to_insert = []
                for i in range(overage_units):
                    units_already_over = max(0, old_used - limit_) + i
                    price_usd = payg_unit_price_usd(plan, kind, units_already_over, limit_)
                    if price_usd is None:
                        # Hard cap or unknown plan — stop billing. Usage
                        # was already incremented above; the tool ran,
                        # but we just don't charge for it. Operator
                        # should investigate the runaway script.
                        logger.warning(
                            "quota: PAYG hard cap reached for user=%s plan=%s kind=%s "
                            "(units_already_over=%d limit=%d) — usage incremented "
                            "but not billed",
                            user_id, plan, kind, units_already_over, limit_,
                        )
                        break
                    # INR users: stamp INR using the fallback rate so the
                    # invoice we eventually create has a real INR amount.
                    # USD users: leave NULL — the webhook will backfill
                    # from Payment.base_amount (Razorpay's actual rate).
                    price_inr = (
                        round(price_usd * USD_TO_INR_FALLBACK, 2)
                        if currency == "INR" else None
                    )
                    rows_to_insert.append((
                        user_id, kind, 1, price_usd, price_inr, currency,
                    ))
                if rows_to_insert:
                    cur.executemany(
                        """INSERT INTO payg_charges
                             (user_id, kind, units,
                              unit_price_usd, unit_price_inr, currency, billed)
                           VALUES (%s, %s, %s, %s, %s, %s, false)""",
                        rows_to_insert,
                    )
                conn.commit()
    except Exception:
        logger.exception("quota: increment+payg failed for user=%s kind=%s", user_id, kind)


def increment_web_searches_sync(user_id: str, n: int = 1) -> None:
    """Fire-and-forget increment from sync code (Tavily curl wrapper).

    Uses sync psycopg2 (not the async pool) since the Tavily curl site
    is sync. Also writes payg_charges rows when the user is over-limit
    and has payg_enabled=true.
    """
    _increment_with_payg(
        user_id, n,
        used_col="web_searches_used", limit_col="web_searches_limit",
        kind="web_search",
    )


def increment_analyses_sync(user_id: str, n: int = 1) -> None:
    """Same as increment_web_searches_sync, but for the deep-analysis (E3)
    meter. Writes payg_charges when over-limit + payg_enabled."""
    _increment_with_payg(
        user_id, n,
        used_col="analyses_used", limit_col="analyses_limit",
        kind="analysis",
    )
