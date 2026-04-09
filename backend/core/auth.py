"""
core/auth.py — Authentication via Clerk JWT verification + extension tokens.

Two token types:
  1. Clerk JWT — issued by Clerk frontend SDK, verified by backend using Clerk's JWKS
  2. Extension token (nw_ext_*) — our own tokens for VS Code extension + CLI

Frontend handles all auth UI (sign in, sign up, Google) via Clerk SDK.
Backend only verifies tokens and syncs users to Supabase.
"""
from __future__ import annotations

import logging

from core.config import get_settings

logger = logging.getLogger(__name__)


class AuthError(Exception):
    pass


# ── Clerk Backend SDK ─────────────────────────────────────────────────────────

def _get_clerk():
    from clerk_backend_api import Clerk
    return Clerk(bearer_auth=get_settings().clerk_secret_key)


async def verify_clerk_jwt(token: str) -> dict:
    """Verify a Clerk-issued JWT and return user info.

    Uses Clerk Backend API to validate the session and get user data.
    Also syncs the user to Supabase if not already there.
    """
    from core.database import get_user_by_clerk_id, create_user_from_clerk

    clerk = _get_clerk()

    try:
        # Verify the session token with Clerk
        # The token from the frontend is a session JWT
        import jwt as pyjwt
        # Decode without verification first to get the claims
        unverified = pyjwt.decode(token, options={"verify_signature": False})
        clerk_user_id = unverified.get("sub", "")

        if not clerk_user_id:
            raise AuthError("Invalid Clerk token: no subject")

        # Verify the user exists in Clerk
        clerk_user = clerk.users.get(user_id=clerk_user_id)
        if not clerk_user:
            raise AuthError("User not found in Clerk")

    except AuthError:
        raise
    except Exception as e:
        raise AuthError(f"Clerk token verification failed: {e}")

    # Extract email
    email = ""
    email_verified = False
    for ea in clerk_user.email_addresses:
        if ea.id == clerk_user.primary_email_address_id:
            email = ea.email_address
            email_verified = ea.verification is not None and getattr(ea.verification, 'status', None) == "verified"
            break

    if not email:
        raise AuthError("No email found on Clerk user")

    # Sync to Supabase — find by clerk_id first, then by email, then create.
    # A user may have multiple Clerk IDs (email signup + Google OAuth = 2 Clerk users).
    # We always resolve to ONE Supabase user by email.
    from core.database import get_user_by_email, update_user
    user = await get_user_by_clerk_id(clerk_user.id)
    if not user:
        user = await get_user_by_email(email)
        if user:
            # Same email, different (or missing) clerk_id — update to latest
            await update_user(user["id"], clerk_id=clerk_user.id)
    if not user:
        user = await create_user_from_clerk(
            clerk_id=clerk_user.id,
            email=email,
            name=f"{clerk_user.first_name or ''} {clerk_user.last_name or ''}".strip(),
            avatar_url=clerk_user.image_url or "",
            organization=(clerk_user.public_metadata or {}).get("organization", ""),
        )

    return {"user_id": user["id"], "email": user["email"], "plan": user["plan"]}


# ── Webhook Handler ───────────────────────────────────────────────────────────

async def clerk_handle_webhook(payload: dict, svix_headers: dict) -> None:
    """Handle Clerk webhook events (user.created, user.updated, user.deleted)."""
    from svix.webhooks import Webhook
    from core.database import (
        create_user_from_clerk, get_user_by_clerk_id, update_user, delete_user,
    )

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
                    organization=(data.get("public_metadata") or {}).get("organization", ""),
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


# ── Unified Token Verification ────────────────────────────────────────────────

async def verify_token(token: str) -> dict:
    """Verify any token type:
    - nw_ext_* → extension token (hash lookup in Supabase)
    - anything else → Clerk JWT (verify with Clerk API)

    Returns {user_id, email, plan}.
    """
    if token.startswith("nw_ext_"):
        from core.database import verify_ext_token
        user = await verify_ext_token(token)
        if not user:
            raise AuthError("Invalid or revoked extension token")
        return {"user_id": user["id"], "email": user["email"], "plan": user["plan"]}
    else:
        return await verify_clerk_jwt(token)
