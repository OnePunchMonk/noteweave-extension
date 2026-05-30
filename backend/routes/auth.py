"""
routes/auth.py — Custom auth endpoints.

Three flows:
  1. Email/password signup → send verification code → verify → get JWT
  2. Email/password login → get JWT
  3. Google OAuth → exchange code → get JWT
  4. Token verification (JWT or extension token)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, EmailStr

from core.auth import (
    AuthError,
    create_jwt,
    decode_jwt,
    generate_email_code,
    google_exchange_code,
    hash_password,
    revoke_jti,
    send_verification_email,
    verify_password,
    verify_token,
)
from core.config import get_settings
from core.database import (
    create_user_from_clerk as _create_user,  # reuse existing function
    get_user_by_email,
    get_user_by_id,
    update_user,
)
from core.disposable_emails import is_disposable_email
from core.email_typos import suggest_email_correction
from core.rate_limit import RateLimitExceeded, check_rate_limit_by_ip

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    """Best-effort caller IP. Trusts X-Forwarded-For's leftmost entry when
    present (set by our reverse proxy); falls back to the socket peer."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else ""


async def _enforce_auth_rate_limit(request: Request, endpoint: str) -> None:
    try:
        await check_rate_limit_by_ip(_client_ip(request), endpoint)
    except RateLimitExceeded as e:
        raise HTTPException(
            status_code=429,
            detail=str(e),
            headers={"Retry-After": str(e.retry_after)},
        )


# ── Schemas ──────────────────────────────────────────────────────────────────

class SignupRequest(BaseModel):
    email: EmailStr
    password: str
    name: str = ""
    # Browser IANA timezone (e.g. "Europe/Amsterdam"). Sent by the
    # frontend as a GeoIP fallback hint for users behind SSH tunnels
    # or proxies where request.client.host is loopback / private.
    client_timezone: str | None = None

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str

class GoogleAuthRequest(BaseModel):
    code: str
    redirect_uri: str = ""
    # Optional: org the user typed during signup ("Tell us about you" screen).
    # Stored as claimed_org (unverified). To unlock the 1M-token tier the user
    # must then verify via /org/request-code → /org/verify-code.
    claimed_org: str | None = None
    # Browser IANA timezone — same GeoIP fallback as SignupRequest.
    client_timezone: str | None = None

class ResendCodeRequest(BaseModel):
    email: EmailStr


# ── Email/Password Signup ────────────────────────────────────────────────────

@router.post("/signup")
async def signup(req: SignupRequest, request: Request):
    """Register with email + password. Sends a 6-digit verification code."""
    await _enforce_auth_rate_limit(request, "auth_signup")
    existing = await get_user_by_email(req.email)
    # Reject re-signup regardless of verified status. Allowing re-signup on
    # an unverified record overwrote the bcrypt hash, which let an attacker
    # who knows a victim's email prepare a takeover (race the victim's
    # verification with their own password). Existing users hit /resend-code
    # if they lost their code; password reset flow handles forgotten passwords.
    if existing:
        if existing.get("email_verified"):
            raise HTTPException(status_code=409, detail="Email already registered")
        raise HTTPException(
            status_code=409,
            detail="Signup already in progress for this email. Use resend-code to get a new verification code.",
        )

    if len(req.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")

    if is_disposable_email(req.email):
        raise HTTPException(
            status_code=400,
            detail="Disposable email addresses are not allowed.",
        )

    suggestion = suggest_email_correction(req.email)
    if suggestion:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "email_typo",
                "message": f"Looks like a typo. Did you mean {suggestion}?",
                "suggestion": suggestion,
            },
        )

    pw_hash = hash_password(req.password)
    code = generate_email_code()
    code_expires = datetime.now(timezone.utc) + timedelta(minutes=10)

    # GeoIP at signup — best-effort. Used later to route /dashboard/
    # billing to Razorpay (IN) vs PayPal (non-IN). NULL is fine; the
    # frontend treats unknown as "show $ / PayPal options" (safe default
    # because Indian users specifically need ₹ recurring).
    #
    # detect_country tries the real public IP first via ipapi.co; on
    # localhost / SSH-tunnel dev that's loopback and returns None, so
    # it falls back to the browser-supplied IANA timezone (e.g.
    # "Europe/Amsterdam" → "NL").
    from core.geoip import detect_country, client_ip_from_request
    country: str | None = None
    try:
        country = await detect_country(
            ip=client_ip_from_request(request),
            timezone=req.client_timezone,
        )
    except Exception:
        pass

    from core.database import get_pool
    import uuid
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO users (id, email, password_hash, name, auth_provider,
                                  email_code, email_code_expires, plan, tokens_used,
                                  tokens_limit, country,
                                  sub_status, trial_started_at, trial_ends_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                       'trialing', now(), now() + INTERVAL '14 days')""",
            uuid.UUID(str(uuid.uuid4())), req.email, pw_hash, req.name, "email",
            code, code_expires, "free", 0, 220_000, country,
        )

    await send_verification_email(req.email, code)
    return {"message": "Verification code sent to your email", "email": req.email}


# ── Email Verification ───────────────────────────────────────────────────────

@router.post("/verify-email")
async def verify_email(req: VerifyEmailRequest, request: Request):
    """Verify the 6-digit code. Returns JWT on success."""
    await _enforce_auth_rate_limit(request, "auth_verify_email")
    user = await get_user_by_email(req.email)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    stored_code = user.get("email_code")
    expires = user.get("email_code_expires")

    # Per-email attempt counter (Redis). 6 digits = 900k codes; without a
    # counter an attacker can brute-force within the 10-minute window.
    # Lock after 5 failed attempts; counter resets when a fresh code is
    # issued via /resend-code (see below).
    from core.redis_client import get_redis as _get_redis
    _r = await _get_redis()
    _attempt_key = f"verify_email_attempts:{req.email.lower()}"
    _MAX_ATTEMPTS = 5
    try:
        _attempts = int(await _r.get(_attempt_key) or 0)
    except Exception:
        _attempts = 0
    if _attempts >= _MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="Too many invalid attempts. Request a new code via resend-code.",
        )

    if not stored_code or stored_code != req.code:
        try:
            new_count = await _r.incr(_attempt_key)
            if new_count == 1:
                await _r.expire(_attempt_key, 900)  # 15 min window
        except Exception:
            pass
        raise HTTPException(status_code=400, detail="Invalid verification code")

    if expires and isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    if expires and expires < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Verification code expired")

    # Mark as verified, clear code, reset attempt counter.
    await update_user(
        user["id"],
        email_verified=True,
        email_code=None,
        email_code_expires=None,
    )
    try:
        await _r.delete(_attempt_key)
    except Exception:
        pass

    token = create_jwt(user["id"], user["email"], user.get("plan", "free"))
    return {
        "token": token,
        "user_id": user["id"],
        "email": user["email"],
        "name": user.get("name", ""),
        "plan": user.get("plan", "free"),
    }


# ── Resend Code ──────────────────────────────────────────────────────────────

@router.post("/resend-code")
async def resend_code(req: ResendCodeRequest, request: Request):
    """Resend verification code to email."""
    await _enforce_auth_rate_limit(request, "auth_resend_code")
    user = await get_user_by_email(req.email)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.get("email_verified"):
        raise HTTPException(status_code=400, detail="Email already verified")

    code = generate_email_code()
    code_expires = datetime.now(timezone.utc) + timedelta(minutes=10)
    await update_user(user["id"], email_code=code, email_code_expires=code_expires)
    # Reset the brute-force counter for this email — fresh code, fresh budget.
    try:
        from core.redis_client import get_redis as _get_redis
        _r = await _get_redis()
        await _r.delete(f"verify_email_attempts:{req.email.lower()}")
    except Exception:
        pass
    await send_verification_email(req.email, code)
    return {"message": "Verification code resent"}


# ── Email/Password Login ─────────────────────────────────────────────────────

@router.post("/login")
async def login(req: LoginRequest, request: Request):
    """Login with email + password. Returns JWT."""
    await _enforce_auth_rate_limit(request, "auth_login")
    user = await get_user_by_email(req.email)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if not user.get("password_hash"):
        raise HTTPException(
            status_code=401,
            detail="This account uses Google sign-in. Please use Google to log in.",
        )

    if not verify_password(req.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if not user.get("email_verified"):
        # Resend code automatically
        code = generate_email_code()
        code_expires = datetime.now(timezone.utc) + timedelta(minutes=10)
        await update_user(user["id"], email_code=code, email_code_expires=code_expires)
        await send_verification_email(req.email, code)
        raise HTTPException(
            status_code=403,
            detail="Email not verified. A new verification code has been sent.",
        )

    token = create_jwt(user["id"], user["email"], user.get("plan", "free"))
    return {
        "token": token,
        "user_id": user["id"],
        "email": user["email"],
        "name": user.get("name", ""),
        "plan": user.get("plan", "free"),
    }


# ── Google OAuth ─────────────────────────────────────────────────────────────

@router.post("/google")
async def google_auth(req: GoogleAuthRequest, request: Request):
    """Exchange Google OAuth authorization code for a JWT.
    Frontend redirects to Google, gets a code, sends it here."""
    try:
        s = get_settings()
        redirect_uri = req.redirect_uri or f"{s.frontend_url}/auth/google/callback"
        info = await google_exchange_code(req.code, redirect_uri)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))

    # Block disposable-email Google accounts (rare but possible with workspace
    # domains pointed at throwaway services).
    if is_disposable_email(info["email"]):
        raise HTTPException(
            status_code=400,
            detail="Disposable email addresses are not allowed.",
        )

    claimed_org = (req.claimed_org or "").strip() or None

    # Find or create user
    user = await get_user_by_email(info["email"])
    if user:
        # Link google_id if not already
        updates = {}
        if not user.get("google_id"):
            updates["google_id"] = info["google_id"]
        if not user.get("name") and info["name"]:
            updates["name"] = info["name"]
        if not user.get("avatar_url") and info["avatar_url"]:
            updates["avatar_url"] = info["avatar_url"]
        if not user.get("email_verified"):
            updates["email_verified"] = True
        # Capture claimed_org on returning users who didn't have one yet
        # (covers the "I signed up before this feature shipped" case).
        if claimed_org and not user.get("claimed_org"):
            updates["claimed_org"] = claimed_org
            if not user.get("organization"):
                updates["organization"] = claimed_org
        if updates:
            await update_user(user["id"], **updates)
            user.update(updates)
    else:
        # Create new user from Google. Default to 100k tokens, org_verified=false.
        # The user must verify with an org email via /org/verify-code to upgrade.

        # Best-effort country detection — IP first, browser timezone as
        # fallback when the IP is loopback / private (SSH tunnel, proxy).
        from core.geoip import detect_country, client_ip_from_request
        country: str | None = None
        try:
            country = await detect_country(
                ip=client_ip_from_request(request),
                timezone=req.client_timezone,
            )
        except Exception:
            pass

        from core.database import get_pool
        import uuid
        pool = await get_pool()
        user_id = str(uuid.uuid4())
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO users (id, email, google_id, name, avatar_url,
                                      auth_provider, email_verified, plan,
                                      tokens_used, tokens_limit,
                                      claimed_org, organization, org_verified, country,
                                      sub_status, trial_started_at, trial_ends_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
                           'trialing', now(), now() + INTERVAL '14 days')
                   RETURNING *""",
                uuid.UUID(user_id), info["email"], info["google_id"], info["name"],
                info["avatar_url"], "google", True, "free", 0, 220_000,
                claimed_org, claimed_org or "", False, country,
            )
        user = dict(row)
        for k, v in user.items():
            if hasattr(v, 'hex'):  # UUID
                user[k] = str(v)

    token = create_jwt(user["id"], user["email"], user.get("plan", "free"))
    return {
        "token": token,
        "user_id": user["id"],
        "email": user["email"],
        "name": user.get("name", ""),
        "avatar_url": user.get("avatar_url", ""),
        "plan": user.get("plan", "free"),
        "needs_onboarding": not bool(user.get("claimed_org") or user.get("organization")),
        "org_verified": bool(user.get("org_verified")),
        "claimed_org": user.get("claimed_org") or user.get("organization") or None,
        "tokens_limit": user.get("tokens_limit", 220_000),
    }


# ── Google OAuth Config (frontend needs client_id) ──────────────────────────

@router.get("/google/config")
async def google_config():
    """Return the Google OAuth client ID for the frontend."""
    s = get_settings()
    if not s.google_client_id:
        raise HTTPException(status_code=501, detail="Google OAuth not configured")
    return {"client_id": s.google_client_id}


# ── Token Verification (unchanged) ──────────────────────────────────────────

@router.post("/verify-token")
async def verify_token_endpoint(request: Request):
    """Verify a JWT or extension token. Returns user profile."""
    auth_header = request.headers.get("authorization", "")
    # Lightweight platform telemetry so prod logs reveal whether auth
    # failures correlate with a specific OS (e.g. Linux SecretStorage
    # quirks). Headers are sent by the extension client; absent for
    # webapp callers (which is fine — we only care about the extension).
    platform_hdr = request.headers.get("x-nw-platform", "") or "unknown"
    os_release = request.headers.get("x-nw-os-release", "") or ""
    secret_store_hdr = request.headers.get("x-nw-secret-store", "") or "unknown"
    ext_version = request.headers.get("x-nw-ext-version", "") or ""

    if not auth_header.startswith("Bearer "):
        try:
            from core.logger import get_logger as _gl
            _gl(__name__).warning(
                "auth.verify_token.missing_bearer",
                platform=platform_hdr, os_release=os_release[:40],
                secret_store=secret_store_hdr, ext_version=ext_version,
            )
        except Exception:
            pass
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = auth_header.removeprefix("Bearer ").strip()
    try:
        user = await verify_token(token)
        full = await get_user_by_id(user["user_id"])
        try:
            from core.logger import get_logger as _gl
            _gl(__name__).info(
                "auth.verify_token.ok",
                user_id=user["user_id"], platform=platform_hdr,
                os_release=os_release[:40], secret_store=secret_store_hdr,
                ext_version=ext_version,
            )
        except Exception:
            pass
        return {
            "valid": True,
            "user_id": user["user_id"],
            "email": user["email"],
            "plan": user["plan"],
            "name": full.get("name", "") if full else "",
            "avatar_url": full.get("avatar_url", "") if full else "",
            "organization": full.get("organization", "") if full else "",
            "claimed_org": (full.get("claimed_org") if full else None) or
                           (full.get("organization") if full else None) or None,
            "org_verified": bool(full.get("org_verified")) if full else False,
            "org_email": full.get("org_email") if full else None,
            "email_verified": full.get("email_verified", False) if full else False,
            "tokens_used": full.get("tokens_used", 0) if full else 0,
            "tokens_limit": full.get("tokens_limit", 0) if full else 0,
            "created_at": full.get("created_at", "") if full else "",
            # ── Billing model (migration 010) ──
            "analyses_used": full.get("analyses_used", 0) if full else 0,
            "analyses_limit": full.get("analyses_limit", 0) if full else 0,
            "web_searches_used": full.get("web_searches_used", 0) if full else 0,
            "web_searches_limit": full.get("web_searches_limit", 0) if full else 0,
            "sub_status": full.get("sub_status", "none") if full else "none",
            "trial_ends_at": full.get("trial_ends_at") if full else None,
            "payg_enabled": bool(full.get("payg_enabled", False)) if full else False,
            "opt_out_training": bool(full.get("opt_out_training", False)) if full else False,
            "admin_override": bool(full.get("admin_override", False)) if full else False,
        }
    except AuthError as e:
        try:
            from core.logger import get_logger as _gl
            _gl(__name__).warning(
                "auth.verify_token.failed",
                error=str(e)[:200], platform=platform_hdr,
                os_release=os_release[:40], secret_store=secret_store_hdr,
                ext_version=ext_version,
            )
        except Exception:
            pass
        raise HTTPException(status_code=401, detail=str(e))


# ── Logout ───────────────────────────────────────────────────────────────────

@router.post("/logout")
async def logout(request: Request):
    """Revoke the JWT used to authenticate this request. After this, the
    same token will be rejected by /verify-token and every authed route.
    Extension tokens (nw_ext_*) are managed via /users/me/tokens — not here."""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = auth_header.removeprefix("Bearer ").strip()
    if token.startswith("nw_ext_"):
        # No-op for extension tokens: those are revoked via DELETE /users/me/tokens/{id}.
        return {"message": "Use /users/me/tokens to revoke extension tokens."}
    try:
        decoded = decode_jwt(token)
    except AuthError:
        # Already invalid — treat as success so logout is idempotent.
        return {"message": "Logged out."}
    jti = decoded.get("jti", "")
    if jti:
        await revoke_jti(jti)
    return {"message": "Logged out."}
