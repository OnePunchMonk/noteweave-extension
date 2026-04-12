"""
core/auth.py — Custom authentication: Google OAuth + email/password + JWT sessions.

Replaces Clerk. Three auth flows:
  1. Google OAuth — user signs in with Google, backend exchanges code for profile
  2. Email/password — signup with email+password, verify via 6-digit code
  3. Extension tokens (nw_ext_*) — for VS Code extension + CLI (unchanged)

All authenticated requests use self-issued JWTs (HS256, 7-day expiry).
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import jwt as pyjwt
import httpx

from core.config import get_settings

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
JWT_EXPIRY_DAYS = 7


class AuthError(Exception):
    pass


# ── JWT helpers ──────────────────────────────────────────────────────────────

def create_jwt(user_id: str, email: str, plan: str = "free") -> str:
    """Issue a self-signed JWT for a verified user."""
    s = get_settings()
    payload = {
        "sub": user_id,
        "email": email,
        "plan": plan,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(days=JWT_EXPIRY_DAYS),
    }
    return pyjwt.encode(payload, s.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_jwt(token: str) -> dict:
    """Decode and verify a self-issued JWT. Returns {user_id, email, plan}."""
    s = get_settings()
    try:
        payload = pyjwt.decode(token, s.jwt_secret, algorithms=[JWT_ALGORITHM])
        # Validate required fields exist (our JWTs always have sub + email)
        if "sub" not in payload or "email" not in payload:
            # Log the payload keys to help diagnose what token was sent
            logger.warning("JWT missing required fields. Keys present: %s", list(payload.keys()))
            raise AuthError("Invalid token format: not a NoteWeave JWT")
        return {
            "user_id": payload["sub"],
            "email": payload["email"],
            "plan": payload.get("plan", "free"),
        }
    except pyjwt.ExpiredSignatureError:
        raise AuthError("Token expired")
    except pyjwt.InvalidTokenError as e:
        raise AuthError(f"Invalid token: {e}")


# ── Password helpers ─────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    import bcrypt
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    """Verify a password against its bcrypt hash."""
    import bcrypt
    return bcrypt.checkpw(password.encode(), hashed.encode())


# ── Email verification ───────────────────────────────────────────────────────

def generate_email_code() -> str:
    """Generate a 6-digit verification code."""
    return f"{secrets.randbelow(900000) + 100000}"


async def send_verification_email(to_email: str, code: str) -> None:
    """Send a verification code via SMTP."""
    s = get_settings()
    if not s.smtp_host:
        logger.warning("SMTP not configured — code for %s is: %s", to_email, code)
        return

    msg = EmailMessage()
    msg["Subject"] = f"NoteWeave — Verification code: {code}"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Your NoteWeave verification code is:\n\n"
        f"  {code}\n\n"
        f"This code expires in 10 minutes.\n"
        f"If you didn't request this, ignore this email."
    )

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Verification email sent to %s", to_email)
    except Exception as e:
        logger.error("Failed to send email to %s: %s", to_email, e)
        raise AuthError("Failed to send verification email")


# ── Google OAuth ─────────────────────────────────────────────────────────────

async def google_exchange_code(code: str, redirect_uri: str) -> dict:
    """Exchange a Google OAuth authorization code for user info.

    Returns: {google_id, email, name, avatar_url, email_verified}
    """
    s = get_settings()
    if not s.google_client_id or not s.google_client_secret:
        raise AuthError("Google OAuth not configured")

    async with httpx.AsyncClient() as client:
        # Exchange code for tokens
        token_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": s.google_client_id,
                "client_secret": s.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if token_resp.status_code != 200:
            raise AuthError(f"Google token exchange failed: {token_resp.text}")

        tokens = token_resp.json()
        access_token = tokens.get("access_token")
        if not access_token:
            raise AuthError("No access token in Google response")

        # Get user info
        userinfo_resp = await client.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if userinfo_resp.status_code != 200:
            raise AuthError("Failed to fetch Google user info")

        info = userinfo_resp.json()
        return {
            "google_id": info["id"],
            "email": info["email"],
            "name": info.get("name", ""),
            "avatar_url": info.get("picture", ""),
            "email_verified": info.get("verified_email", False),
        }


# ── Unified token verification ──────────────────────────────────────────────

async def verify_token(token: str) -> dict:
    """Verify any token type:
    - nw_ext_* → extension token (hash lookup in DB)
    - anything else → self-issued JWT

    Returns {user_id, email, plan}.
    """
    if token.startswith("nw_ext_"):
        from core.database import verify_ext_token
        user = await verify_ext_token(token)
        if not user:
            raise AuthError("Invalid or revoked extension token")
        return {"user_id": user["id"], "email": user["email"], "plan": user["plan"]}
    else:
        return decode_jwt(token)
