"""
core/database.py — Async Supabase client for user management, ext tokens, and usage tracking.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid

from supabase._async.client import AsyncClient, create_client

from core.config import get_settings

_client: AsyncClient | None = None

PLAN_LIMITS = {
    "free": 100_000,
    "pro": 1_000_000,
    "team": 5_000_000,
}


async def get_db() -> AsyncClient:
    global _client
    if _client is None:
        s = get_settings()
        _client = await create_client(s.supabase_url, s.supabase_key)
    return _client


# ── User CRUD ─────────────────────────────────────────────────────────────────

async def create_user_from_clerk(
    clerk_id: str, email: str, name: str = "", avatar_url: str = "",
    organization: str = "",
) -> dict:
    """Create or update a user from Clerk data. Handles duplicate emails gracefully."""
    db = await get_db()

    # Check if user already exists by email
    existing = await get_user_by_email(email)
    if existing:
        # Link the clerk_id if not already linked
        updates = {"clerk_id": clerk_id}
        if name and not existing.get("name"):
            updates["name"] = name
        if avatar_url and not existing.get("avatar_url"):
            updates["avatar_url"] = avatar_url
        if organization and not existing.get("organization"):
            updates["organization"] = organization
        await db.table("users").update(updates).eq("id", existing["id"]).execute()
        existing.update(updates)
        return existing

    row = {
        "id": str(uuid.uuid4()),
        "clerk_id": clerk_id,
        "email": email,
        "name": name,
        "avatar_url": avatar_url,
        "organization": organization,
        "plan": "free",
        "tokens_used": 0,
        "tokens_limit": PLAN_LIMITS["free"],
        "email_verified": False,
    }
    result = await db.table("users").insert(row).execute()
    return result.data[0]


async def get_user_by_clerk_id(clerk_id: str) -> dict | None:
    db = await get_db()
    result = await db.table("users").select("*").eq("clerk_id", clerk_id).execute()
    return result.data[0] if result.data else None


async def get_user_by_email(email: str) -> dict | None:
    db = await get_db()
    result = await db.table("users").select("*").eq("email", email).execute()
    return result.data[0] if result.data else None


async def get_user_by_id(user_id: str) -> dict | None:
    db = await get_db()
    result = await db.table("users").select("*").eq("id", user_id).execute()
    return result.data[0] if result.data else None


async def update_user(user_id: str, **fields) -> dict | None:
    db = await get_db()
    result = await db.table("users").update(fields).eq("id", user_id).execute()
    return result.data[0] if result.data else None


async def delete_user(user_id: str) -> None:
    db = await get_db()
    await db.table("users").delete().eq("id", user_id).execute()


async def update_user_plan(user_id: str, plan: str) -> dict | None:
    if plan not in PLAN_LIMITS:
        raise ValueError(f"Invalid plan: {plan}. Must be one of {list(PLAN_LIMITS.keys())}")
    return await update_user(user_id, plan=plan, tokens_limit=PLAN_LIMITS[plan])


# ── Extension Tokens ──────────────────────────────────────────────────────────

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_ext_token(user_id: str, name: str = "default") -> str:
    """Generate a new extension token. Returns the plaintext token (shown once)."""
    token = f"nw_ext_{secrets.token_urlsafe(32)}"
    db = await get_db()
    await db.table("ext_tokens").insert({
        "user_id": user_id,
        "token_hash": _hash_token(token),
        "name": name,
    }).execute()
    return token


async def verify_ext_token(token: str) -> dict | None:
    """Verify an extension token. Returns user dict or None."""
    token_hash = _hash_token(token)
    db = await get_db()
    result = await db.table("ext_tokens").select(
        "id, user_id, revoked"
    ).eq("token_hash", token_hash).execute()

    if not result.data:
        return None
    row = result.data[0]
    if row["revoked"]:
        return None

    # Update last_used_at
    await db.table("ext_tokens").update(
        {"last_used_at": "now()"}
    ).eq("id", row["id"]).execute()

    # Get the user
    return await get_user_by_id(row["user_id"])


async def list_ext_tokens(user_id: str) -> list[dict]:
    db = await get_db()
    result = await db.table("ext_tokens").select(
        "id, name, created_at, last_used_at, revoked"
    ).eq("user_id", user_id).eq("revoked", False).order("created_at", desc=True).execute()
    return result.data or []


async def revoke_ext_token(token_id: str, user_id: str) -> bool:
    db = await get_db()
    result = await db.table("ext_tokens").update(
        {"revoked": True}
    ).eq("id", token_id).eq("user_id", user_id).execute()
    return bool(result.data)


# ── Token Usage Tracking ──────────────────────────────────────────────────────

async def log_token_usage(
    user_id: str, session_id: str, agent: str, model: str,
    input_tokens: int = 0, output_tokens: int = 0,
) -> None:
    db = await get_db()
    await db.table("token_usage").insert({
        "user_id": user_id,
        "session_id": session_id,
        "agent": agent,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }).execute()

    total = input_tokens + output_tokens
    if total > 0:
        await db.rpc("increment_tokens_used", {"uid": user_id, "amount": total}).execute()


async def get_user_usage(user_id: str) -> dict:
    db = await get_db()
    result = await db.table("users").select(
        "tokens_used, tokens_limit"
    ).eq("id", user_id).execute()
    if not result.data:
        return {"tokens_used": 0, "tokens_limit": 0, "remaining": 0}
    row = result.data[0]
    return {
        "tokens_used": row["tokens_used"],
        "tokens_limit": row["tokens_limit"],
        "remaining": max(0, row["tokens_limit"] - row["tokens_used"]),
    }


async def get_usage_breakdown(user_id: str) -> list[dict]:
    """Get token usage grouped by agent and model."""
    db = await get_db()
    result = await db.table("token_usage").select(
        "agent, model, input_tokens, output_tokens"
    ).eq("user_id", user_id).execute()

    breakdown: dict[str, dict] = {}
    for row in (result.data or []):
        key = f"{row['agent']}:{row['model']}"
        if key not in breakdown:
            breakdown[key] = {"agent": row["agent"], "model": row["model"], "input_tokens": 0, "output_tokens": 0, "calls": 0}
        breakdown[key]["input_tokens"] += row["input_tokens"] or 0
        breakdown[key]["output_tokens"] += row["output_tokens"] or 0
        breakdown[key]["calls"] += 1

    return list(breakdown.values())


async def check_quota(user_id: str) -> bool:
    usage = await get_user_usage(user_id)
    return usage["remaining"] > 0
