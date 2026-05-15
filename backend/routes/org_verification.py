"""
routes/org_verification.py — Org-email verification → 1M token upgrade.

Flow:
  1. POST /org/request-code   { org_email, claimed_org? }
       Sends a 6-digit code to the user's work email. Validates that the
       address isn't a free-mail provider or a disposable-mail domain.
       Returns 200 on success. Body deliberately echoes the masked target
       so the client can show "we sent a code to a••@audria.tech".

  2. POST /org/verify-code    { code }
       User submits the 6-digit code. On success:
         - org_verified = true
         - org_email    = the email we sent the code to
         - tokens_limit bumped to 1M (but only if currently <= 100k; we never
           reduce an already-bumped admin override like 5M)
       Returns the updated user dict so the frontend can refresh.

  3. POST /org/skip
       User dismissed the prompt. Just clears the in-flight code; the user
       stays at 100k, org_verified=false. Pure UX endpoint (so we can show
       the banner less aggressively after a dismiss).

All three require Bearer-auth; the user must already be signed in.

Hardening (mirrors /auth/verify-email):
  - Per-user attempt counter in Redis: 5 invalid codes → temp lock.
  - 15-minute expiry on the code.
  - lock_timeout-style explicit expiry stored on the row, not just TTL'd.
  - Disposable-domain block at /request-code so attackers can't verify with
    `someone@mailinator.com`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from core.auth import (
    AuthError,
    generate_email_code,
    send_org_verification_email,
)
from core.database import get_pool, get_user_by_id, update_user
from core.disposable_emails import is_disposable_email, is_free_mail_domain
from core.rate_limit import RateLimitExceeded, check_rate_limit_by_ip
from routes._deps import require_auth

router = APIRouter(prefix="/org", tags=["org-verification"])


# Mirrors the value used by /auth/signup (100k = free-tier default).
DEFAULT_TOKEN_LIMIT = 100_000
VERIFIED_TOKEN_LIMIT = 1_000_000
CODE_TTL_MINUTES = 15
MAX_ATTEMPTS = 5


# ── Schemas ──────────────────────────────────────────────────────────────────

class RequestCodeBody(BaseModel):
    org_email: EmailStr
    # Optional — if the user wants to update the claimed org at the same time
    # they verify (e.g. they left it blank at signup, now they're filling it in).
    claimed_org: str | None = Field(default=None, max_length=200)


class VerifyCodeBody(BaseModel):
    code: str = Field(min_length=6, max_length=6)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else ""


async def _enforce_rate_limit(request: Request, endpoint: str) -> None:
    try:
        await check_rate_limit_by_ip(_client_ip(request), endpoint)
    except RateLimitExceeded as e:
        raise HTTPException(
            status_code=429,
            detail=str(e),
            headers={"Retry-After": str(e.retry_after)},
        )


async def _org_email_claimed_by_other_user(org_email: str, current_user_id: str) -> bool:
    """True if another (verified) user has already claimed this org_email.

    Stops the same human from double-dipping the 1M tier by signing up with
    multiple personal emails and verifying each one against the same work
    address. Case-insensitive — emails are not case-sensitive in practice.

    Why "verified" only: leaves room for the same user to retry verification
    after a failed attempt without tripping over their own in-flight code.
    An unverified `org_email` row is just a draft.
    """
    import uuid as _uuid
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id FROM users
               WHERE lower(org_email) = lower($1)
                 AND org_verified = TRUE
                 AND id <> $2
               LIMIT 1""",
            org_email,
            _uuid.UUID(current_user_id),
        )
    return row is not None


def _mask_email(email: str) -> str:
    """`alice@audria.tech` -> `a••••@audria.tech` for UI confirmation."""
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 1:
        return f"{local}••••@{domain}"
    return f"{local[0]}{'•' * max(2, len(local) - 1)}@{domain}"


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.post("/request-code")
async def request_code(
    body: RequestCodeBody,
    request: Request,
    auth: dict = Depends(require_auth),
):
    """Send an org-verification code to the supplied work email."""
    await _enforce_rate_limit(request, "org_request_code")

    org_email = body.org_email.strip().lower()

    # Reject free-mail addresses — `you@gmail.com` doesn't prove org membership.
    if is_free_mail_domain(org_email):
        raise HTTPException(
            status_code=400,
            detail=(
                "Use your work or school email — personal-email providers "
                "(Gmail, Yahoo, Outlook, …) can't verify an organization."
            ),
        )

    # Reject disposables.
    if is_disposable_email(org_email):
        raise HTTPException(
            status_code=400,
            detail="Disposable email addresses are not allowed.",
        )

    user = await get_user_by_id(auth["user_id"])
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Already verified — nothing to do. Surface a 409 so the UI can route
    # the user back to dashboard instead of letting them re-send a code.
    if user.get("org_verified"):
        raise HTTPException(status_code=409, detail="Org already verified")

    # Dedup: one verified-org-email per real person. Block early so we don't
    # spend an SMTP send on an address that can't be used to upgrade anyway.
    if await _org_email_claimed_by_other_user(org_email, user["id"]):
        raise HTTPException(
            status_code=409,
            detail=(
                "This work email is already verified on another Noteweave "
                "account. Sign in to that account to use the 1M-token tier, "
                "or contact contact@noteweave.io if you've lost access."
            ),
        )

    code = generate_email_code()
    expires = datetime.now(timezone.utc) + timedelta(minutes=CODE_TTL_MINUTES)

    updates: dict = {
        "org_email": org_email,
        "org_verification_code": code,
        "org_verification_expires": expires,
    }
    if body.claimed_org:
        updates["claimed_org"] = body.claimed_org.strip()
        # Also mirror into the legacy `organization` column so existing UI
        # surfaces (profile dropdown, etc.) keep working.
        updates["organization"] = body.claimed_org.strip()

    await update_user(user["id"], **updates)

    # Reset attempt counter for this user — fresh code, fresh budget.
    try:
        from core.redis_client import get_redis as _get_redis
        _r = await _get_redis()
        await _r.delete(f"org_verify_attempts:{user['id']}")
    except Exception:
        pass

    try:
        await send_org_verification_email(
            org_email, code, body.claimed_org or user.get("claimed_org") or "",
        )
    except AuthError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return {
        "message": "Verification code sent",
        "org_email_masked": _mask_email(org_email),
        "expires_in_minutes": CODE_TTL_MINUTES,
    }


@router.post("/verify-code")
async def verify_code(
    body: VerifyCodeBody,
    request: Request,
    auth: dict = Depends(require_auth),
):
    """Submit the 6-digit code. On success → org_verified=true + 1M tokens."""
    await _enforce_rate_limit(request, "org_verify_code")

    user = await get_user_by_id(auth["user_id"])
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.get("org_verified"):
        return {
            "message": "Already verified",
            "org_verified": True,
            "tokens_limit": user.get("tokens_limit", VERIFIED_TOKEN_LIMIT),
        }

    stored = user.get("org_verification_code")
    expires = user.get("org_verification_expires")
    if not stored:
        raise HTTPException(
            status_code=400,
            detail="No code requested. Call /org/request-code first.",
        )

    # Per-user attempt counter (Redis). Same pattern as /auth/verify-email.
    from core.redis_client import get_redis as _get_redis
    _r = await _get_redis()
    _attempt_key = f"org_verify_attempts:{user['id']}"
    try:
        attempts = int(await _r.get(_attempt_key) or 0)
    except Exception:
        attempts = 0
    if attempts >= MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="Too many invalid attempts. Request a new code.",
        )

    if stored != body.code:
        try:
            new_count = await _r.incr(_attempt_key)
            if new_count == 1:
                await _r.expire(_attempt_key, 900)  # 15 min window
        except Exception:
            pass
        raise HTTPException(status_code=400, detail="Invalid verification code")

    if isinstance(expires, str):
        try:
            expires = datetime.fromisoformat(expires)
        except ValueError:
            expires = None
    if expires and expires < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Verification code expired")

    # Re-check dedup at the actual verification moment. Belt-and-suspenders
    # against a race where two users requested codes for the same org_email
    # simultaneously and one of them verified first.
    org_email = user.get("org_email") or ""
    if org_email and await _org_email_claimed_by_other_user(org_email, user["id"]):
        raise HTTPException(
            status_code=409,
            detail=(
                "This work email is already verified on another Noteweave "
                "account. Sign in to that account to use the 1M-token tier."
            ),
        )

    # Decide new tokens_limit: only bump if the user is currently at-or-below
    # the free-tier default. Admin-issued overrides (5M, 2B, etc.) are never
    # touched — verification on top of an override just flips the flag.
    current_limit = int(user.get("tokens_limit") or 0)
    new_limit = (
        VERIFIED_TOKEN_LIMIT
        if current_limit <= DEFAULT_TOKEN_LIMIT
        else current_limit
    )

    updated = await update_user(
        user["id"],
        org_verified=True,
        org_verification_code=None,
        org_verification_expires=None,
        tokens_limit=new_limit,
    )

    try:
        await _r.delete(_attempt_key)
    except Exception:
        pass

    return {
        "message": "Org verified",
        "org_verified": True,
        "org_email": updated.get("org_email") if updated else None,
        "tokens_limit": new_limit,
        "tokens_used": updated.get("tokens_used", 0) if updated else 0,
    }


@router.post("/skip")
async def skip(
    request: Request,
    auth: dict = Depends(require_auth),
):
    """Dismiss the verification prompt. Clears any in-flight code; the user
    remains at 100k tokens, org_verified=false. We mirror the dismissal into
    Redis with a 7-day TTL so the frontend can suppress the banner for a
    week — UX only, no security implication.
    """
    await _enforce_rate_limit(request, "org_skip")

    user = await get_user_by_id(auth["user_id"])
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Clear in-flight code if any. (Don't touch org_verified; leave tokens_limit.)
    if user.get("org_verification_code"):
        await update_user(
            user["id"],
            org_verification_code=None,
            org_verification_expires=None,
        )

    try:
        from core.redis_client import get_redis as _get_redis
        _r = await _get_redis()
        await _r.setex(f"org_verify_dismissed:{user['id']}", 7 * 24 * 3600, "1")
    except Exception:
        pass

    return {"message": "Dismissed", "suppress_banner_days": 7}


@router.get("/status")
async def org_status(auth: dict = Depends(require_auth)):
    """Read-only status for the dashboard banner.

    Returns:
      - org_verified: bool
      - claimed_org: str | None  (what the user typed)
      - org_email: str | None    (the address they verified with, if any)
      - tokens_limit, tokens_used
      - banner_suppressed: bool  (true if user clicked /skip within last 7d)
    """
    user = await get_user_by_id(auth["user_id"])
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    banner_suppressed = False
    try:
        from core.redis_client import get_redis as _get_redis
        _r = await _get_redis()
        banner_suppressed = bool(await _r.get(f"org_verify_dismissed:{user['id']}"))
    except Exception:
        pass

    return {
        "org_verified": bool(user.get("org_verified")),
        "claimed_org": user.get("claimed_org") or user.get("organization") or None,
        "org_email": user.get("org_email"),
        "tokens_limit": user.get("tokens_limit", DEFAULT_TOKEN_LIMIT),
        "tokens_used": user.get("tokens_used", 0),
        "banner_suppressed": banner_suppressed,
    }
