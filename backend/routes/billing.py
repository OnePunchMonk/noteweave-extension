"""
routes/billing.py — Plans, trial, pay-as-you-go, Razorpay (stubbed).

The Razorpay integration is **stubbed**: the endpoints accept and persist
plan changes server-side so the rest of the system (quota gates, teams,
opt-out) works end-to-end, but no actual charge is created. When we wire
real Razorpay, swap the stub branches in `start_subscription` and the
webhook handler — the surrounding state machine + DB tables stay.

Endpoints
─────────
  GET  /billing/plans            — public, lists plan tiers + prices
  GET  /billing/status           — current plan, trial countdown, usage, payg
  POST /billing/start-trial      — flips Free user onto a 14-day Pro/Premium trial
  POST /billing/upgrade          — switches plan immediately (stub Razorpay)
  POST /billing/cancel           — flag sub for cancellation at period end
  POST /billing/payg/toggle      — flip pay-as-you-go on/off
  POST /billing/training/toggle  — flip opt_out_training on/off
  POST /billing/webhook/razorpay — Razorpay webhook receiver (stub)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.database import get_pool
from routes._deps import require_auth

router = APIRouter(prefix="/billing", tags=["billing"])
logger = logging.getLogger(__name__)


# ── Razorpay client (lazy, returns None if keys missing → falls back to stub) ──

_rzp_client = None


def _razorpay():
    """Lazy-construct the Razorpay SDK client. Returns None when keys
    aren't configured — caller treats that as 'stub mode' (legacy path).

    Reads via pydantic-settings (which loads `.env`) instead of os.environ
    directly so the same lookup works whether the var lives in .env or
    is exported in the shell.
    """
    global _rzp_client
    if _rzp_client is not None:
        return _rzp_client
    from core.config import get_settings
    s = get_settings()
    if not s.razorpay_key_id or not s.razorpay_key_secret:
        return None
    try:
        import razorpay
        _rzp_client = razorpay.Client(auth=(s.razorpay_key_id, s.razorpay_key_secret))
        return _rzp_client
    except Exception:
        logger.exception("razorpay: SDK init failed")
        return None


def _plan_id_for(plan: str) -> str | None:
    """Map our internal plan slug → the Razorpay plan_id from settings."""
    from core.config import get_settings
    s = get_settings()
    return {
        "pro":     s.razorpay_pro_plan_id,
        "premium": s.razorpay_premium_plan_id,
    }.get(plan) or None


def _webhook_secret() -> str:
    from core.config import get_settings
    return get_settings().razorpay_webhook_secret


# ── Plan catalog (single source of truth) ───────────────────────────────

PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "name": "Free",
        "price_inr_per_month": 0,
        "tokens_limit": 200_000,
        "analyses_limit": 4,
        "web_searches_limit": 10,
        "seat_cap": 1,
        "features": [
            "4 paper analyses (one-time)",
            "10 web searches",
            "14-day trial of Pro features",
        ],
    },
    "pro": {
        "name": "Pro",
        "price_inr_per_month": 1925,        # ₹1925 ≈ $20 @ ₹96.24/USD
        "price_usd_per_month": 19.99,       # PayPal one-off (non-IN users)
        "tokens_limit": 1_500_000,
        "analyses_limit": 40,
        "web_searches_limit": 250,
        "seat_cap": 5,
        "payg_inr_per_analysis": 24,        # paise per analysis ~ $0.25
        "payg_inr_per_seat": 48,            # paise per seat ~ $0.50
        "features": [
            "40 deep analysis credits",
            "250 web searches",
            "No data used for training (opt-in)",
        ],
    },
    "premium": {
        "name": "Premium",
        "price_inr_per_month": 3850,        # ₹3850 ≈ $40 @ ₹96.24/USD
        "price_usd_per_month": 39.97,       # PayPal one-off (non-IN users)
        "tokens_limit": 4_000_000,
        "analyses_limit": 100,
        "web_searches_limit": 1000,
        "seat_cap": 10,
        "payg_inr_per_analysis": 14,
        "payg_inr_per_seat": 24,
        "features": [
            "100 deep analysis credits",
            "1000 web searches",
            "No data used for training (opt-in)",
        ],
    },
    "enterprise": {
        "name": "Enterprise",
        "price_inr_per_month": None,       # contact us
        "tokens_limit": 2_000_000_000,
        "analyses_limit": 2_147_483_647,
        "web_searches_limit": 2_147_483_647,
        "seat_cap": 100,
        "trial_days": 0,
        "features": [
            "Independent VPCs",
            "Zero data retention",
            "Custom pricing",
        ],
    },
}


def _apply_plan_columns(plan: str) -> dict[str, Any]:
    """Returns the {tokens_limit, analyses_limit, web_searches_limit} we
    should write when flipping a user to `plan`. Resets usage counters.
    """
    p = PLANS.get(plan)
    if not p:
        raise HTTPException(status_code=400, detail=f"unknown plan: {plan}")
    return {
        "tokens_limit": p["tokens_limit"],
        "analyses_limit": p["analyses_limit"],
        "web_searches_limit": p["web_searches_limit"],
    }


# ── Schemas ─────────────────────────────────────────────────────────────

class UpgradeRequest(BaseModel):
    plan: Literal["free", "pro", "premium", "enterprise"]


class ToggleRequest(BaseModel):
    enabled: bool


# ── Routes ──────────────────────────────────────────────────────────────

@router.get("/plans")
async def list_plans() -> dict:
    """Public — used by /pricing and /dashboard/billing pages."""
    return {"plans": PLANS}


@router.get("/status")
async def billing_status(user: dict = Depends(require_auth)) -> dict:
    """Everything the dashboard needs to render the billing card.

    Includes:
      - `country` (ISO-2, set at signup via GeoIP, NULL = unknown)
      - `billing_country` (user-chosen override, falls through to country)
      - `effective_country` (the one /dashboard/billing actually uses
        to pick Razorpay vs PayPal — billing_country ?? country)
      - `plan_expires_at` + `plan_days_left` for PayPal one-off users
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT plan, sub_status, trial_started_at, trial_ends_at,
                      admin_override, payg_enabled, opt_out_training,
                      razorpay_customer_id, razorpay_sub_id,
                      tokens_used, tokens_limit,
                      analyses_used, analyses_limit,
                      web_searches_used, web_searches_limit,
                      country, billing_country, plan_expires_at
               FROM users WHERE id = $1""",
            uuid.UUID(user["user_id"]),
        )
    if not row:
        raise HTTPException(status_code=404, detail="user not found")
    d = dict(row)
    # Days remaining in trial (negative if expired).
    days_left = None
    if d["sub_status"] == "trialing" and d["trial_ends_at"]:
        delta = d["trial_ends_at"] - datetime.now(timezone.utc)
        days_left = max(0, int(delta.total_seconds() // 86400))
    d["trial_days_left"] = days_left

    # Effective country drives the Razorpay-vs-PayPal split on the
    # frontend. User-chosen override wins; otherwise GeoIP from signup.
    d["effective_country"] = d["billing_country"] or d["country"]

    # PayPal one-off remaining days (NULL when on a Razorpay sub or free).
    plan_days_left = None
    if d["plan_expires_at"]:
        delta = d["plan_expires_at"] - datetime.now(timezone.utc)
        plan_days_left = max(0, int(delta.total_seconds() // 86400))
    d["plan_days_left"] = plan_days_left

    return d


@router.post("/upgrade")
async def upgrade(body: UpgradeRequest, user: dict = Depends(require_auth)) -> dict:
    """Initiate a Razorpay subscription for Pro/Premium, OR cancel back to
    free/enterprise (special-cased).

    Flow for paid plans:
      1. Ensure a Razorpay customer exists (create if missing, store id).
      2. Create a Razorpay subscription against the plan_id.
      3. Return the `short_url` — frontend redirects the user there.
      4. Plan flip in our DB happens ONLY on `subscription.activated`
         webhook arriving at /billing/webhook/razorpay. Until then the
         user stays on their current plan with sub_status='pending'.

    For free / enterprise we keep the legacy stub flip (no Razorpay
    artifact needed — enterprise is a sales motion, free is just downgrade).
    """
    plan = body.plan
    pool = await get_pool()

    # Cross-method conflict guard: don't let a Razorpay sub start if the
    # user has an active PayPal-paid period running. They'd be charged
    # twice for overlapping coverage. Suggest cancel or wait.
    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT plan_expires_at FROM users WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
    if existing and existing["plan_expires_at"]:
        if existing["plan_expires_at"] > datetime.now(timezone.utc) and plan not in ("free", "enterprise"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "You have an active one-off payment period until "
                    f"{existing['plan_expires_at'].date()}. "
                    "Wait for it to end or contact support to switch to subscription."
                ),
            )

    # Free + enterprise: stub-flip immediately, no Razorpay.
    if plan in ("free", "enterprise"):
        cols = _apply_plan_columns(plan)
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE users
                   SET plan = $2,
                       sub_status = CASE WHEN $2 = 'free' THEN 'none' ELSE 'active' END,
                       tokens_limit = $3, analyses_limit = $4, web_searches_limit = $5,
                       tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                       trial_ends_at = NULL
                   WHERE id = $1""",
                uuid.UUID(user["user_id"]), plan,
                cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
            )
        logger.info("billing.upgrade user=%s plan=%s (no-charge)", user["user_id"], plan)
        return {"plan": plan, "sub_status": "active" if plan != "free" else "none"}

    # Pro / Premium: real Razorpay flow.
    rzp = _razorpay()
    plan_id = _plan_id_for(plan)
    if not rzp or not plan_id:
        # Razorpay keys / plan IDs missing — fall back to immediate flip so
        # local dev without Razorpay still works. Logs a warning so prod
        # never silently degrades to stub.
        logger.warning("billing.upgrade FALLBACK_STUB user=%s plan=%s (razorpay unconfigured)",
                       user["user_id"], plan)
        cols = _apply_plan_columns(plan)
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE users
                   SET plan = $2, sub_status = 'active',
                       tokens_limit = $3, analyses_limit = $4, web_searches_limit = $5,
                       tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                       trial_ends_at = NULL
                   WHERE id = $1""",
                uuid.UUID(user["user_id"]), plan,
                cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
            )
        return {"plan": plan, "sub_status": "active", "stub": True}

    # 1. Fetch user row (need email + existing razorpay refs).
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            """SELECT email, name, razorpay_customer_id, razorpay_sub_id
               FROM users WHERE id = $1""",
            uuid.UUID(user["user_id"]),
        )
    if not urow:
        raise HTTPException(status_code=404, detail="user not found")

    # 2. Ensure Razorpay customer.
    customer_id = urow["razorpay_customer_id"]
    if not customer_id:
        try:
            customer = rzp.customer.create({
                "name": urow["name"] or urow["email"].split("@")[0],
                "email": urow["email"],
                "fail_existing": "0",  # if an RZP customer with that email exists, return it
                "notes": {"noteweave_user_id": user["user_id"]},
            })
            customer_id = customer["id"]
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE users SET razorpay_customer_id = $2 WHERE id = $1",
                    uuid.UUID(user["user_id"]), customer_id,
                )
        except Exception as e:
            logger.exception("razorpay: customer create failed")
            raise HTTPException(status_code=502, detail=f"Razorpay customer error: {e}")

    # 3. Reuse existing pending sub if one exists for the same plan.
    #    Without this, every "Upgrade to Pro" click creates a NEW Razorpay
    #    subscription — if the user opens the modal, dismisses, and clicks
    #    again, we leave orphaned subs that auto-fail and trigger
    #    "payment failed" emails per dismissed attempt. Reuse instead.
    #
    #    Reusable when: status is 'created' or 'authenticated' (not yet
    #    paid, not cancelled), and the plan_id matches what was requested.
    #    If the plan differs (e.g. user clicked Pro then Premium), we
    #    cancel the old one and create fresh — they semantically wanted
    #    to switch.
    sub = None
    existing_sub_id = urow["razorpay_sub_id"]
    if existing_sub_id:
        try:
            existing = rzp.subscription.fetch(existing_sub_id)
            existing_status = existing.get("status", "")
            existing_plan_id = existing.get("plan_id", "")
            if existing_status in ("created", "authenticated") and existing_plan_id == plan_id:
                logger.info(
                    "billing.upgrade reusing pending sub user=%s sub=%s plan=%s",
                    user["user_id"], existing_sub_id, plan,
                )
                sub = existing
            elif existing_status in ("created", "authenticated") and existing_plan_id != plan_id:
                # Plan changed — kill the old sub so it doesn't auto-fail
                # and email the user.
                try:
                    rzp.subscription.cancel(existing_sub_id, {"cancel_at_cycle_end": 0})
                    logger.info(
                        "billing.upgrade cancelled stale sub user=%s sub=%s (plan changed)",
                        user["user_id"], existing_sub_id,
                    )
                except Exception:
                    logger.warning("billing.upgrade: failed to cancel stale sub %s", existing_sub_id)
            # active/cancelled/halted/expired → don't touch, just create fresh.
        except Exception as e:
            # Sub no longer exists in Razorpay (race with mode switch /
            # test→live, or a manual cancel via dashboard). Fall through.
            logger.warning(
                "billing.upgrade: existing sub %s not fetchable (%s) — creating fresh",
                existing_sub_id, e,
            )

    # 4. Create a fresh subscription if we couldn't reuse one.
    if sub is None:
        try:
            sub = rzp.subscription.create({
                "plan_id": plan_id,
                "customer_id": customer_id,
                "total_count": 60,
                "customer_notify": 1,  # Razorpay sends invoice email on each charge
                "notes": {
                    "noteweave_user_id": user["user_id"],
                    "noteweave_plan": plan,
                },
            })
        except Exception as e:
            logger.exception("razorpay: subscription create failed")
            raise HTTPException(status_code=502, detail=f"Razorpay subscription error: {e}")

    short_url = sub.get("short_url")
    sub_id = sub.get("id")

    # 4. Record pending state. We DO NOT flip the plan yet — webhook does
    #    that on subscription.activated.
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE users
               SET razorpay_sub_id = $2,
                   sub_status = 'pending'
               WHERE id = $1""",
            uuid.UUID(user["user_id"]), sub_id,
        )
        await conn.execute(
            """INSERT INTO billing_events (user_id, event_type, razorpay_id, payload)
               VALUES ($1, 'subscription.created', $2, $3::jsonb)""",
            uuid.UUID(user["user_id"]), sub_id, json.dumps({"plan": plan, "short_url": short_url}),
        )

    logger.info("billing.upgrade user=%s plan=%s sub=%s short_url=%s",
                user["user_id"], plan, sub_id, short_url)
    from core.config import get_settings as _gs
    return {
        "plan": plan,
        "sub_status": "pending",
        "razorpay_subscription_id": sub_id,
        "razorpay_customer_id": customer_id,
        # Frontend uses these to open the Razorpay JS Checkout modal.
        # `key` is the public key_id (safe to expose); secret stays
        # backend-only.
        "razorpay_key_id": _gs().razorpay_key_id,
        # `checkout_url` is the hosted-page fallback — only works if the
        # Razorpay account has Hosted Pages enabled. Production uses the
        # JS SDK with `razorpay_subscription_id` instead.
        "checkout_url": short_url,
    }


class VerifyPaymentRequest(BaseModel):
    """Payload returned by Razorpay's JS Checkout modal after a
    successful payment. The frontend POSTs this to us so we can verify
    the signature server-side and flip the plan immediately (no waiting
    for the webhook)."""
    razorpay_payment_id: str
    razorpay_subscription_id: str
    razorpay_signature: str


@router.post("/verify-payment")
async def verify_payment(
    body: VerifyPaymentRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Server-side verify of the Razorpay modal's signature, then flip
    the user's plan to the one their subscription is for.

    Razorpay signature is HMAC-SHA256 over the literal string
    `payment_id|subscription_id`, signed with the key_secret. Docs:
    https://razorpay.com/docs/payments/subscriptions/integrate-standard-checkout/#verify-the-signature
    """
    from core.config import get_settings as _gs
    secret = _gs().razorpay_key_secret
    if not secret:
        raise HTTPException(status_code=500, detail="Razorpay secret not configured")

    expected = hmac.new(
        secret.encode("utf-8"),
        f"{body.razorpay_payment_id}|{body.razorpay_subscription_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, body.razorpay_signature):
        logger.warning("billing.verify_payment signature mismatch user=%s", user["user_id"])
        raise HTTPException(status_code=400, detail="invalid signature")

    # Fetch the subscription to know which plan to flip to.
    rzp = _razorpay()
    if not rzp:
        raise HTTPException(status_code=500, detail="Razorpay client not configured")
    try:
        sub = rzp.subscription.fetch(body.razorpay_subscription_id)
    except Exception as e:
        logger.exception("razorpay: subscription fetch failed")
        raise HTTPException(status_code=502, detail=f"Razorpay error: {e}")
    notes = sub.get("notes") or {}
    plan = notes.get("noteweave_plan")
    if not plan or plan not in PLANS:
        raise HTTPException(status_code=500, detail=f"Unknown plan in subscription notes: {plan}")

    cols = _apply_plan_columns(plan)
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE users
               SET plan = $2, sub_status = 'active',
                   tokens_limit = $3, analyses_limit = $4, web_searches_limit = $5,
                   tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                   trial_ends_at = NULL
               WHERE id = $1""",
            uuid.UUID(user["user_id"]), plan,
            cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
        )
        await conn.execute(
            """INSERT INTO billing_events (user_id, event_type, razorpay_id, payload)
               VALUES ($1, 'payment.verified', $2, $3::jsonb)""",
            uuid.UUID(user["user_id"]),
            body.razorpay_payment_id,
            json.dumps({"plan": plan, "subscription_id": body.razorpay_subscription_id}),
        )
    logger.info("billing.verify_payment OK user=%s plan=%s", user["user_id"], plan)
    return {"plan": plan, "sub_status": "active"}


@router.post("/cancel")
async def cancel_subscription(user: dict = Depends(require_auth)) -> dict:
    """Cancel Razorpay subscription at period end. The user keeps their
    paid entitlements until the current billing cycle ends; Razorpay
    sends `subscription.completed` then, and our webhook downgrades."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            "SELECT razorpay_sub_id FROM users WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
    if not urow:
        raise HTTPException(status_code=404, detail="user not found")
    sub_id = urow["razorpay_sub_id"]
    rzp = _razorpay()
    if not sub_id or not rzp:
        # No active Razorpay subscription — local cancel (free downgrade).
        cols = _apply_plan_columns("free")
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE users
                   SET plan = 'free', sub_status = 'canceled',
                       tokens_limit = $2, analyses_limit = $3, web_searches_limit = $4,
                       trial_ends_at = NULL
                   WHERE id = $1""",
                uuid.UUID(user["user_id"]),
                cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
            )
        return {"plan": "free", "sub_status": "canceled", "immediate": True}
    try:
        rzp.subscription.cancel(sub_id, {"cancel_at_cycle_end": 1})
    except Exception as e:
        logger.exception("razorpay: subscription cancel failed")
        raise HTTPException(status_code=502, detail=f"Razorpay cancel error: {e}")
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET sub_status = 'canceling' WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
    return {"sub_status": "canceling", "cancel_at_cycle_end": True}


# ── PayPal one-off (non-IN users) ───────────────────────────────────────
#
# Why one-off instead of subscription: Razorpay's PayPal integration
# doesn't support recurring/auto-debit (only cards, UPI, eMandate do).
# So for non-IN users we sell 30-day access at a time. Each successful
# PayPal payment stacks +30 days onto plan_expires_at; nightly cron
# downgrades anyone whose expiry has passed.

class PayPalOrderRequest(BaseModel):
    plan: Literal["pro", "premium"]


@router.post("/paypal/create-order")
async def paypal_create_order(
    body: PayPalOrderRequest, user: dict = Depends(require_auth),
) -> dict:
    """Create a one-off Razorpay Order in USD for the chosen plan.
    PayPal is one of the methods on the Razorpay Checkout modal
    (alongside card / UPI), but only the foreign-currency code path
    surfaces it.

    Refuses if the user has an active Razorpay subscription — they'd
    be paying twice. Refuses if a non-expired plan_expires_at exists
    AND the user is trying to upgrade tier (e.g. Pro→Premium); for
    same-tier renewals, we stack 30 days on top.
    """
    plan = body.plan
    p = PLANS.get(plan)
    if not p or not p.get("price_usd_per_month"):
        raise HTTPException(status_code=400, detail="plan not available for PayPal")

    rzp = _razorpay()
    from core.config import get_settings as _gs
    if not rzp:
        raise HTTPException(status_code=500, detail="Razorpay not configured")

    pool = await get_pool()
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            """SELECT email, name, razorpay_sub_id, plan AS current_plan,
                      plan_expires_at
               FROM users WHERE id = $1""",
            uuid.UUID(user["user_id"]),
        )
    if not urow:
        raise HTTPException(status_code=404, detail="user not found")

    # Conflict guard 1: active Razorpay subscription.
    if urow["razorpay_sub_id"]:
        raise HTTPException(
            status_code=409,
            detail="You have an active subscription. Cancel it before paying via PayPal.",
        )
    # Conflict guard 2: tier-switch mid-period. Same-tier renewal (stack)
    # is allowed; switching Pro→Premium or Premium→Pro mid-period is not.
    if urow["plan_expires_at"] and urow["plan_expires_at"] > datetime.now(timezone.utc):
        if urow["current_plan"] and urow["current_plan"] != plan and urow["current_plan"] not in ("free",):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Active {urow['current_plan']} period until {urow['plan_expires_at'].date()}. "
                    "Wait for it to end before switching tiers."
                ),
            )

    # Convert to cents (Razorpay's smallest USD unit is cent).
    amount_cents = int(round(float(p["price_usd_per_month"]) * 100))

    try:
        order = rzp.order.create({
            "amount": amount_cents,
            "currency": "USD",
            "receipt": f"nw-{user['user_id'][:8]}-{int(datetime.now(timezone.utc).timestamp())}",
            "notes": {
                "noteweave_user_id": user["user_id"],
                "noteweave_plan": plan,
                "noteweave_kind": "oneoff_paypal",
            },
        })
    except Exception as e:
        logger.exception("razorpay: paypal order.create failed")
        raise HTTPException(status_code=502, detail=f"Razorpay order error: {e}")

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO billing_events (user_id, event_type, razorpay_id, payload, payment_kind)
               VALUES ($1, 'oneoff.order_created', $2, $3::jsonb, 'oneoff')""",
            uuid.UUID(user["user_id"]), order["id"],
            json.dumps({"plan": plan, "amount_cents": amount_cents}),
        )

    return {
        "order_id": order["id"],
        "amount": amount_cents,
        "currency": "USD",
        "razorpay_key_id": _gs().razorpay_key_id,
        "plan": plan,
    }


class PayPalVerifyRequest(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


@router.post("/paypal/verify-payment")
async def paypal_verify_payment(
    body: PayPalVerifyRequest, user: dict = Depends(require_auth),
) -> dict:
    """Server-side verify of the Razorpay Checkout result for a one-off
    PayPal/card payment. Razorpay's signature for an Order is:
       HMAC-SHA256(order_id|payment_id, key_secret)
    NOTE the order: order first, then payment. (The subscription verify
    uses payment|subscription — different direction. Easy to mix up.)
    See https://razorpay.com/docs/payments/server-integration/python/payment-gateway/build-integration/#16-verify-payment-signature

    On success: stack +30 days on plan_expires_at, flip plan to the
    purchased tier, write a billing_events row.
    """
    from core.config import get_settings as _gs
    secret = _gs().razorpay_key_secret
    if not secret:
        raise HTTPException(status_code=500, detail="Razorpay secret not configured")

    expected = hmac.new(
        secret.encode("utf-8"),
        f"{body.razorpay_order_id}|{body.razorpay_payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, body.razorpay_signature):
        logger.warning(
            "paypal.verify signature mismatch user=%s payment=%s order=%s",
            user["user_id"], body.razorpay_payment_id, body.razorpay_order_id,
        )
        raise HTTPException(status_code=400, detail="invalid signature")

    rzp = _razorpay()
    if not rzp:
        raise HTTPException(status_code=500, detail="Razorpay client not configured")

    # Pull the order to know which plan this was for. Notes carry
    # noteweave_plan set in create-order. Defensive — never trust
    # frontend-supplied plan field.
    try:
        order = rzp.order.fetch(body.razorpay_order_id)
    except Exception as e:
        logger.exception("razorpay: order fetch failed")
        raise HTTPException(status_code=502, detail=f"Razorpay error: {e}")
    notes = order.get("notes") or {}
    plan = notes.get("noteweave_plan")
    if plan not in PLANS:
        raise HTTPException(status_code=500, detail=f"Unknown plan in order notes: {plan}")
    if order.get("status") != "paid":
        # Could be 'created' or 'attempted' — webhook will catch up later.
        raise HTTPException(
            status_code=409,
            detail=f"Order status is '{order.get('status')}' (not paid yet).",
        )

    # Stack 30 days. If user has an active plan_expires_at in the
    # future, extend that; otherwise start from now.
    cols = _apply_plan_columns(plan)
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE users SET
                 plan = $2,
                 sub_status = 'active',
                 plan_expires_at = CASE
                   WHEN plan_expires_at IS NULL OR plan_expires_at < now()
                     THEN now() + INTERVAL '30 days'
                   ELSE plan_expires_at + INTERVAL '30 days'
                 END,
                 tokens_limit = $3,
                 analyses_limit = $4,
                 web_searches_limit = $5,
                 tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                 trial_ends_at = NULL
               WHERE id = $1""",
            uuid.UUID(user["user_id"]), plan,
            cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
        )
        await conn.execute(
            """INSERT INTO billing_events (user_id, event_type, razorpay_id, payload, payment_kind)
               VALUES ($1, 'oneoff.verified', $2, $3::jsonb, 'oneoff')""",
            uuid.UUID(user["user_id"]),
            body.razorpay_payment_id,
            json.dumps({"plan": plan, "order_id": body.razorpay_order_id}),
        )

    logger.info("billing.paypal_verify OK user=%s plan=%s", user["user_id"], plan)
    return {"plan": plan, "stacked_days": 30}


# ── Country override (user-chosen) ──────────────────────────────────────

class SetCountryRequest(BaseModel):
    # ISO 3166-1 alpha-2, or "" to clear the override and fall back
    # to the GeoIP-detected country.
    country: str


@router.post("/set-country")
async def set_billing_country(
    body: SetCountryRequest, user: dict = Depends(require_auth),
) -> dict:
    """Lets a user override the auto-detected country for billing
    purposes (e.g. an Indian on a US VPN whose GeoIP misfired).

    Empty string clears the override; we then fall back to
    `users.country` (the value GeoIP returned at signup).
    """
    c = (body.country or "").strip().upper()
    if c and (len(c) != 2 or not c.isalpha()):
        raise HTTPException(status_code=400, detail="country must be ISO-2 (e.g. 'IN', 'US')")
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET billing_country = $2 WHERE id = $1",
            uuid.UUID(user["user_id"]), c or None,
        )
    return {"billing_country": c or None}


@router.post("/admin/expire-paypal-plans")
async def expire_paypal_plans() -> dict:
    """Nightly sweep: downgrades users whose plan_expires_at has passed
    to Free. Safe to call repeatedly; idempotent (each row gets touched
    at most once because the WHERE clause also requires plan != 'free').

    No auth (just an admin/ops endpoint) — restrict via nginx allowlist
    or a header check before exposing publicly. Intended to be hit by
    a cron / tmux loop like:

        tmux new-session -d -s nw-paypal-expiry \\
          'while true; do curl -sX POST http://localhost:7432/billing/admin/expire-paypal-plans; sleep 3600; done'
    """
    pool = await get_pool()
    cols_free = _apply_plan_columns("free")
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """UPDATE users SET
                 plan = 'free',
                 sub_status = 'canceled',
                 tokens_limit = $1,
                 analyses_limit = $2,
                 web_searches_limit = $3,
                 plan_expires_at = NULL
               WHERE plan_expires_at IS NOT NULL
                 AND plan_expires_at < now()
                 AND plan != 'free'
                 AND admin_override = false
               RETURNING id, email""",
            cols_free["tokens_limit"],
            cols_free["analyses_limit"],
            cols_free["web_searches_limit"],
        )
    if rows:
        logger.info("paypal.expiry_sweep downgraded=%d users", len(rows))
        for r in rows:
            logger.info("  → %s (%s)", r["email"], r["id"])
    return {"downgraded": len(rows)}


@router.post("/payg/toggle")
async def toggle_payg(body: ToggleRequest, user: dict = Depends(require_auth)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET payg_enabled = $2 WHERE id = $1",
            uuid.UUID(user["user_id"]), body.enabled,
        )
    return {"payg_enabled": body.enabled}


@router.post("/training/toggle")
async def toggle_training_opt_out(
    body: ToggleRequest, user: dict = Depends(require_auth),
) -> dict:
    """Flip opt_out_training. When True, subsequent LLM calls send
    `x-portkey-debug: false` so Portkey does NOT persist prompt/completion
    bodies. Takes effect on the next pipeline_job (current in-flight
    sessions keep their original setting bound at job start)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET opt_out_training = $2 WHERE id = $1",
            uuid.UUID(user["user_id"]), body.enabled,
        )
    return {"opt_out_training": body.enabled}


@router.get("/invoices")
async def list_invoices(user: dict = Depends(require_auth)) -> dict:
    """Payment history for the current user.

    Fetches both `invoices` (one row per subscription billing cycle) and
    `payments` (one row per attempted charge — covers retries / failures
    not present in the invoices list) from Razorpay, then merges them
    chronologically. Returns empty list for users without an RZP
    customer (free plan, never upgraded).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            "SELECT razorpay_customer_id, razorpay_sub_id FROM users WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
    if not urow or not urow["razorpay_customer_id"]:
        return {"items": []}

    rzp = _razorpay()
    if not rzp:
        return {"items": [], "warning": "Razorpay client not configured"}

    items: list[dict[str, Any]] = []

    # Invoices = one per billing cycle. `short_url` is the hosted PDF link.
    try:
        inv = rzp.invoice.all({
            "customer_id": urow["razorpay_customer_id"],
            "count": 50,
        })
        for i in inv.get("items", []):
            items.append({
                "kind": "invoice",
                "id": i.get("id"),
                "invoice_number": i.get("invoice_number"),
                "status": i.get("status"),                  # paid | issued | expired | ...
                "amount": i.get("amount"),                  # paise
                "amount_paid": i.get("amount_paid"),
                "amount_due": i.get("amount_due"),
                "currency": i.get("currency", "INR"),
                "issued_at": i.get("issued_at"),            # unix ts
                "paid_at": i.get("paid_at"),
                "short_url": i.get("short_url"),            # hosted invoice page + PDF
                "subscription_id": i.get("subscription_id"),
                "description": i.get("description"),
            })
    except Exception:
        logger.exception("razorpay: invoice.all failed")

    return {"items": items}


@router.post("/webhook/razorpay")
async def razorpay_webhook(request: Request) -> dict:
    """Razorpay → us. Verifies HMAC-SHA256, then dispatches.

    Events we act on:
      * subscription.activated — first payment captured → flip user to plan
      * subscription.charged   — recurring payment → reset usage counters
      * subscription.cancelled — user/system canceled before period end
      * subscription.completed — final cycle ran out (total_count exhausted)
      * subscription.halted    — payment failed too many times
      * payment.failed         — informational

    Every event is logged in `billing_events` for audit + idempotency.
    """
    raw_body = await request.body()
    secret = _webhook_secret()
    signature = request.headers.get("x-razorpay-signature", "")

    # 1. Verify signature. Razorpay's docs:
    #    HMAC-SHA256(raw_body, webhook_secret) == header value.
    if secret:
        expected = hmac.new(
            secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            # Forensic logging: shows secret prefix + body prefix +
            # both signatures so we can brute-force which secret
            # Razorpay actually used. Sigs are one-time / non-reusable,
            # safe to log in prod.
            logger.warning(
                "razorpay.webhook signature mismatch: "
                "secret_prefix=%s secret_len=%d "
                "body_len=%d body_prefix=%s "
                "expected=%s... got=%s... "
                "x-razorpay-event-id=%s",
                secret[:8], len(secret),
                len(raw_body), raw_body[:120].decode('utf-8', errors='replace'),
                expected[:16], signature[:16] if signature else '(none)',
                request.headers.get("x-razorpay-event-id", "(none)"),
            )
            raise HTTPException(status_code=400, detail="invalid signature")
    else:
        logger.warning("razorpay.webhook RUNNING WITHOUT SIGNATURE VERIFICATION")

    try:
        body = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")

    event_type = body.get("event", "unknown")
    payload = body.get("payload", {})
    sub_entity = payload.get("subscription", {}).get("entity", {}) or {}
    pay_entity = payload.get("payment", {}).get("entity", {}) or {}
    order_entity = payload.get("order", {}).get("entity", {}) or {}
    sub_id = sub_entity.get("id") or pay_entity.get("subscription_id")
    order_id = order_entity.get("id") or pay_entity.get("order_id")
    # Notes can live on the subscription, payment, OR order entity. Pick
    # the first non-empty one.
    notes = (
        sub_entity.get("notes")
        or pay_entity.get("notes")
        or order_entity.get("notes")
        or {}
    )
    nw_user_id = notes.get("noteweave_user_id")
    plan = notes.get("noteweave_plan")
    kind = notes.get("noteweave_kind")  # 'oneoff_paypal' for one-off path

    logger.info("razorpay.webhook event=%s sub=%s user=%s plan=%s",
                event_type, sub_id, nw_user_id, plan)

    pool = await get_pool()

    # 2. Record event (idempotency check via razorpay_id).
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO billing_events (user_id, event_type, razorpay_id, payload)
               VALUES ($1, $2, $3, $4::jsonb)""",
            uuid.UUID(nw_user_id) if nw_user_id else None,
            event_type, sub_id, json.dumps(body),
        )

        # 3. Dispatch.
        if event_type == "subscription.activated" and nw_user_id and plan:
            cols = _apply_plan_columns(plan)
            await conn.execute(
                """UPDATE users
                   SET plan = $2, sub_status = 'active',
                       tokens_limit = $3, analyses_limit = $4, web_searches_limit = $5,
                       tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                       trial_ends_at = NULL
                   WHERE id = $1""",
                uuid.UUID(nw_user_id), plan,
                cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
            )
        elif event_type == "subscription.charged" and nw_user_id:
            # Recurring charge captured — reset usage counters for the new
            # billing cycle. Plan stays the same.
            await conn.execute(
                """UPDATE users
                   SET tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                       sub_status = 'active'
                   WHERE id = $1""",
                uuid.UUID(nw_user_id),
            )
        elif event_type in ("subscription.cancelled", "subscription.completed") and nw_user_id:
            cols = _apply_plan_columns("free")
            await conn.execute(
                """UPDATE users
                   SET plan = 'free', sub_status = 'canceled',
                       tokens_limit = $2, analyses_limit = $3, web_searches_limit = $4,
                       razorpay_sub_id = NULL
                   WHERE id = $1""",
                uuid.UUID(nw_user_id),
                cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
            )
        elif event_type == "subscription.halted" and nw_user_id:
            await conn.execute(
                "UPDATE users SET sub_status = 'past_due' WHERE id = $1",
                uuid.UUID(nw_user_id),
            )

        # ── One-off PayPal/card backup path. The frontend usually calls
        # /billing/paypal/verify-payment synchronously after checkout
        # closes, which already does the +30-day stack. This webhook
        # is the safety net for the rare case where the frontend
        # callback didn't fire (network blip after Razorpay capture).
        #
        # Idempotency: if the user's plan_expires_at jumped within the
        # last 5 minutes for the same plan, we assume verify-payment
        # already ran and skip — otherwise we'd double-stack.
        elif (
            event_type in ("payment.captured", "order.paid")
            and kind == "oneoff_paypal"
            and nw_user_id
            and plan in PLANS
        ):
            existing = await conn.fetchrow(
                "SELECT plan_expires_at, plan FROM users WHERE id = $1",
                uuid.UUID(nw_user_id),
            )
            recently_stacked = bool(
                existing
                and existing["plan_expires_at"]
                and existing["plan"] == plan
                and existing["plan_expires_at"] > datetime.now(timezone.utc) + timedelta(days=29)
            )
            if not recently_stacked:
                cols = _apply_plan_columns(plan)
                await conn.execute(
                    """UPDATE users SET
                         plan = $2,
                         sub_status = 'active',
                         plan_expires_at = CASE
                           WHEN plan_expires_at IS NULL OR plan_expires_at < now()
                             THEN now() + INTERVAL '30 days'
                           ELSE plan_expires_at + INTERVAL '30 days'
                         END,
                         tokens_limit = $3, analyses_limit = $4, web_searches_limit = $5,
                         tokens_used = 0, analyses_used = 0, web_searches_used = 0,
                         trial_ends_at = NULL
                       WHERE id = $1""",
                    uuid.UUID(nw_user_id), plan,
                    cols["tokens_limit"], cols["analyses_limit"], cols["web_searches_limit"],
                )
                logger.info("oneoff.webhook stacked +30d user=%s plan=%s", nw_user_id, plan)
            else:
                logger.info("oneoff.webhook idempotent skip user=%s (recently stacked)", nw_user_id)

    return {"received": True, "event": event_type}
