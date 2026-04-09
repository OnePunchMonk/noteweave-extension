"""
core/auth.py — Authentication via Clerk Backend API + extension tokens.

Two token types:
  1. Session JWT (issued by us after Clerk login) — for dashboard/web
  2. Extension token (nw_ext_*) — for VS Code extension + CLI
"""
from __future__ import annotations

import time

import jwt

from core.config import get_settings


class AuthError(Exception):
    pass


# ── Clerk Backend API ─────────────────────────────────────────────────────────

def _get_clerk():
    """Lazy-init Clerk Backend SDK client."""
    from clerk_backend_api import Clerk
    return Clerk(bearer_auth=get_settings().clerk_secret_key)


async def clerk_signup(email: str, password: str, name: str = "", organization: str = "") -> dict:
    """Create user in Clerk + Supabase. Returns user dict."""
    from core.database import create_user_from_clerk, get_user_by_email

    existing = await get_user_by_email(email)
    if existing:
        raise AuthError("Email already registered")

    clerk = _get_clerk()
    first_name = name.split()[0] if name else ""
    last_name = " ".join(name.split()[1:]) if name and len(name.split()) > 1 else ""

    clerk_user = clerk.users.create(request={
        "email_address": [email],
        "password": password,
        "first_name": first_name,
        "last_name": last_name,
        "public_metadata": {"organization": organization},
    })

    user = await create_user_from_clerk(
        clerk_id=clerk_user.id,
        email=email,
        name=name,
        avatar_url=clerk_user.image_url or "",
        organization=organization,
    )

    token = _create_session_token(user)
    return {"token": token, "user_id": user["id"], "email": email, "plan": user["plan"]}


async def clerk_login(email: str, password: str) -> dict:
    """Verify credentials via Clerk, return session JWT."""
    from core.database import get_user_by_email, create_user_from_clerk

    clerk = _get_clerk()

    # Find user in Clerk by email
    clerk_users = clerk.users.list(email_address=[email])
    if not clerk_users:
        raise AuthError("User not found", 404)

    clerk_user = clerk_users[0]

    # Verify password via Clerk
    try:
        clerk.users.verify_password(user_id=clerk_user.id, request={"password": password})
    except Exception:
        raise AuthError("Invalid password", 401)

    # Get or create Supabase user
    user = await get_user_by_email(email)
    if not user:
        user = await create_user_from_clerk(
            clerk_id=clerk_user.id,
            email=email,
            name=f"{clerk_user.first_name or ''} {clerk_user.last_name or ''}".strip(),
            avatar_url=clerk_user.image_url or "",
        )

    token = _create_session_token(user)
    return {"token": token, "user_id": user["id"], "email": email, "plan": user["plan"]}


async def clerk_google_redirect() -> str:
    """Return the Google OAuth redirect URL from Clerk."""
    s = get_settings()
    # Clerk OAuth redirect — the frontend redirects the user here
    return (
        f"https://accounts.clerk.dev/v1/oauth_authorize"
        f"?response_type=code"
        f"&client_id={s.clerk_publishable_key}"
        f"&redirect_uri={s.clerk_publishable_key}"  # configured in Clerk dashboard
        f"&scope=openid+email+profile"
        f"&provider=google"
    )


async def clerk_handle_webhook(payload: dict, svix_headers: dict) -> None:
    """Handle Clerk webhook events (user.created, user.updated, user.deleted)."""
    from svix.webhooks import Webhook
    from core.database import (
        create_user_from_clerk, get_user_by_clerk_id, update_user, delete_user,
    )

    # Verify webhook signature
    s = get_settings()
    if s.clerk_webhook_secret:
        wh = Webhook(s.clerk_webhook_secret)
        wh.verify(payload, svix_headers)

    event_type = payload.get("type", "")
    data = payload.get("data", {})

    if event_type == "user.created":
        clerk_id = data.get("id", "")
        email = ""
        for ea in data.get("email_addresses", []):
            if ea.get("id") == data.get("primary_email_address_id"):
                email = ea.get("email_address", "")
                break
        if clerk_id and email:
            existing = await get_user_by_clerk_id(clerk_id)
            if not existing:
                await create_user_from_clerk(
                    clerk_id=clerk_id,
                    email=email,
                    name=f"{data.get('first_name', '')} {data.get('last_name', '')}".strip(),
                    avatar_url=data.get("image_url", ""),
                )

    elif event_type == "user.updated":
        clerk_id = data.get("id", "")
        user = await get_user_by_clerk_id(clerk_id)
        if user:
            email = ""
            for ea in data.get("email_addresses", []):
                if ea.get("id") == data.get("primary_email_address_id"):
                    email = ea.get("email_address", "")
                    break
            verified = any(
                ea.get("verification", {}).get("status") == "verified"
                for ea in data.get("email_addresses", [])
            )
            updates = {}
            if email:
                updates["email"] = email
            updates["name"] = f"{data.get('first_name', '')} {data.get('last_name', '')}".strip()
            updates["avatar_url"] = data.get("image_url", "")
            updates["email_verified"] = verified
            await update_user(user["id"], **updates)

    elif event_type == "user.deleted":
        clerk_id = data.get("id", "")
        user = await get_user_by_clerk_id(clerk_id)
        if user:
            await delete_user(user["id"])


# ── Session JWT (our own tokens) ─────────────────────────────────────────────

def _create_session_token(user: dict) -> str:
    secret = get_settings().jwt_secret
    payload = {
        "user_id": user["id"],
        "email": user["email"],
        "plan": user["plan"],
        "exp": int(time.time()) + 86400 * 30,  # 30 days
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def verify_session_token(token: str) -> dict:
    """Verify our session JWT. Returns {user_id, email, plan}."""
    secret = get_settings().jwt_secret
    try:
        return jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise AuthError("Token expired")
    except jwt.InvalidTokenError:
        raise AuthError("Invalid token")


# ── Unified token verification ────────────────────────────────────────────────

async def verify_token(token: str) -> dict:
    """Verify any token type — extension token (nw_ext_*) or session JWT.
    Returns {user_id, email, plan}."""
    if token.startswith("nw_ext_"):
        from core.database import verify_ext_token
        user = await verify_ext_token(token)
        if not user:
            raise AuthError("Invalid or revoked extension token")
        return {"user_id": user["id"], "email": user["email"], "plan": user["plan"]}
    else:
        return verify_session_token(token)
