"""
routes/users.py — User profile, usage stats, plan management, extension tokens.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from routes._deps import require_auth
from core.database import (
    get_user_by_id,
    get_user_usage,
    get_usage_breakdown,
    get_usage_events,
    get_usage_timeseries,
    get_tool_usage_breakdown,
    get_user_activity,
    update_user_plan,
    create_ext_token,
    list_ext_tokens,
    revoke_ext_token,
    check_quota,
    PLAN_LIMITS,
)

router = APIRouter(prefix="/users", tags=["users"])


# ── Profile ───────────────────────────────────────────────────────────────────

@router.get("/me")
async def get_my_profile(user: dict = Depends(require_auth)):
    """Get current user profile."""
    full_user = await get_user_by_id(user["user_id"])
    if not full_user:
        raise HTTPException(status_code=404, detail="User not found")
    # Don't expose internal fields
    return {
        "user_id": full_user["id"],
        "email": full_user["email"],
        "name": full_user.get("name", ""),
        "avatar_url": full_user.get("avatar_url", ""),
        "organization": full_user.get("organization", ""),
        "plan": full_user["plan"],
        "email_verified": full_user.get("email_verified", False),
        "tokens_used": full_user.get("tokens_used", 0),
        "tokens_limit": full_user.get("tokens_limit", 0),
        "created_at": full_user.get("created_at", ""),
        # ── Billing model fields (migration 010) ──
        "analyses_used": full_user.get("analyses_used", 0),
        "analyses_limit": full_user.get("analyses_limit", 0),
        "web_searches_used": full_user.get("web_searches_used", 0),
        "web_searches_limit": full_user.get("web_searches_limit", 0),
        "sub_status": full_user.get("sub_status", "none"),
        "trial_ends_at": full_user.get("trial_ends_at"),
        "payg_enabled": bool(full_user.get("payg_enabled", False)),
        "opt_out_training": bool(full_user.get("opt_out_training", False)),
        "admin_override": bool(full_user.get("admin_override", False)),
    }


# ── Usage ─────────────────────────────────────────────────────────────────────

@router.get("/me/usage")
async def get_my_usage(user: dict = Depends(require_auth)):
    """Get token + tool usage stats.

    `breakdown` stays for backward-compat (per agent+model LLM tokens).
    `tool_usage` is new: per agent+tool_name call counts and time,
    so the UI can show that e.g. exploration ran search_papers 3×
    and download_and_read 2× even though those tools burn no LLM tokens.
    """
    usage = await get_user_usage(user["user_id"])
    breakdown = await get_usage_breakdown(user["user_id"])
    tool_usage = await get_tool_usage_breakdown(user["user_id"])
    return {
        **usage,
        "breakdown": breakdown,
        "tool_usage": tool_usage,
    }


# ── Usage (events + timeseries for Usage page) ───────────────────────────────

@router.get("/me/usage/events")
async def get_my_usage_events(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_auth),
):
    """Paginated raw token_usage rows — each row is one API call."""
    return await get_usage_events(user["user_id"], limit=limit, offset=offset)


@router.get("/me/usage/timeseries")
async def get_my_usage_timeseries(
    days: int = Query(30, ge=1, le=365),
    user: dict = Depends(require_auth),
):
    """Daily token usage grouped by agent for the stacked chart."""
    series = await get_usage_timeseries(user["user_id"], days=days)
    return {"series": series, "days": days}


# ── Activity (heatmap) ────────────────────────────────────────────────────────

@router.get("/me/activity")
async def get_my_activity(user: dict = Depends(require_auth)):
    """Daily activity counts over the past ~53 weeks for the heatmap."""
    activity = await get_user_activity(user["user_id"])
    return {"activity": activity}


# ── Extension status (live WS presence) ──────────────────────────────────────

@router.get("/me/extension-status")
async def get_my_extension_status(user: dict = Depends(require_auth)):
    """Has this user's Noteweave extension been active within the last ~60s,
    and on which IDE host(s)?

    Read-only Redis lookup. Returns:
      {
        "connected": bool,        # any host pinged within USER_LAST_SEEN_ACTIVE_WINDOW
        "last_seen": "<ISO 8601>" | null,
        "host_apps": ["Cursor", "Visual Studio Code", ...],
      }
    Multiple hosts can be active simultaneously (e.g. extension running in
    VS Code and Cursor on the same machine). Dashboard polls every 30s and
    renders the full list in the status pill.
    """
    from core.redis_client import get_redis
    from core.session_store import (
        AsyncSessionStore,
        USER_LAST_SEEN_ACTIVE_WINDOW,
    )
    from datetime import datetime, timedelta, timezone

    redis = await get_redis()
    last_seen = await AsyncSessionStore.get_user_last_seen(redis, user["user_id"])
    host_apps = await AsyncSessionStore.get_user_active_hosts(
        redis, user["user_id"], window_seconds=USER_LAST_SEEN_ACTIVE_WINDOW,
    )
    connected = False
    if last_seen:
        try:
            dt = datetime.fromisoformat(last_seen)
            now = datetime.now(dt.tzinfo or timezone.utc)
            connected = (now - dt) <= timedelta(seconds=USER_LAST_SEEN_ACTIVE_WINDOW)
        except Exception:
            # Malformed timestamp — treat as offline, don't crash the dashboard.
            connected = False
    return {
        "connected": connected,
        "last_seen": last_seen,
        "host_apps": host_apps,
    }


# ── Research IDE Sessions ─────────────────────────────────────────────────────

@router.get("/me/sessions")
async def list_my_sessions(user: dict = Depends(require_auth), limit: int = Query(50, ge=1, le=200)):
    """List the most-recent Research IDE chat sessions for the current user."""
    from core.redis_client import get_redis
    from core.session_store import AsyncSessionStore
    redis = await get_redis()
    sessions = await AsyncSessionStore.list_user_sessions(redis, user["user_id"], limit=limit)
    return {"sessions": sessions}


# ── Update Profile ────────────────────────────────────────────────────────────

class UpdateProfileRequest(BaseModel):
    name: str | None = None
    organization: str | None = None


@router.put("/me")
async def update_my_profile(req: UpdateProfileRequest, user: dict = Depends(require_auth)):
    """Update user profile fields (name, organization)."""
    from core.database import update_user
    fields = {k: v for k, v in req.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    updated = await update_user(user["user_id"], **fields)
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return updated


# ── Plan ──────────────────────────────────────────────────────────────────────

class PlanRequest(BaseModel):
    plan: str  # "free", "pro", "team"


@router.post("/me/plan")
async def change_plan(req: PlanRequest, user: dict = Depends(require_auth)):
    """Change user plan. Updates token limit."""
    if req.plan not in PLAN_LIMITS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid plan: {req.plan}. Options: {list(PLAN_LIMITS.keys())}",
        )
    updated = await update_user_plan(user["user_id"], req.plan)
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return {
        "plan": req.plan,
        "tokens_limit": PLAN_LIMITS[req.plan],
        "message": f"Plan changed to {req.plan}.",
    }


@router.get("/me/plan/options")
async def get_plan_options():
    """List available plans."""
    return {
        "plans": [
            {"name": "free", "tokens_limit": 220_000, "price": "$0"},
            {"name": "pro", "tokens_limit": 1_000_000, "price": "TBD"},
            {"name": "team", "tokens_limit": 5_000_000, "price": "TBD"},
        ]
    }


# ── Extension Tokens ──────────────────────────────────────────────────────────

class TokenRequest(BaseModel):
    name: str = "default"


@router.post("/me/tokens")
async def generate_ext_token(req: TokenRequest, user: dict = Depends(require_auth)):
    """Generate a new extension token. The plaintext token is returned ONCE.

    Any prior active tokens with the same name are auto-revoked (rotation).
    The webapp surfaces `rotated_count` so the user knows older same-named
    tokens were just invalidated.
    """
    result = await create_ext_token(user["user_id"], req.name)
    return {
        "token": result["token"],
        "name": req.name,
        "expires_at": result["expires_at"],
        "rotated_count": result.get("rotated_count", 0),
        "message": "Save this token — it won't be shown again.",
    }


@router.get("/me/tokens")
async def list_my_tokens(user: dict = Depends(require_auth)):
    """List active extension tokens (hashed — plaintext not stored)."""
    tokens = await list_ext_tokens(user["user_id"])
    return {"tokens": tokens}


@router.delete("/me/tokens/{token_id}")
async def revoke_my_token(token_id: str, user: dict = Depends(require_auth)):
    """Revoke an extension token."""
    success = await revoke_ext_token(token_id, user["user_id"])
    if not success:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"message": "Token revoked."}


# ── Delete Account ────────────────────────────────────────────────────────────

@router.delete("/me")
async def delete_my_account(user: dict = Depends(require_auth)):
    """Permanently delete user account, all tokens, usage, and session state."""
    import uuid as _uuid
    from core.database import delete_user, purge_user_redis_data, get_pool
    from core.auth import revoke_all_user_tokens, user_kill_channel
    from core.redis_client import get_redis

    user_full = await get_user_by_id(user["user_id"])
    if not user_full:
        raise HTTPException(status_code=404, detail="User not found")

    # Revoke ext_tokens explicitly BEFORE deleting the user. The FK has
    # ON DELETE CASCADE, but cascading happens on the user-row delete (last
    # step), so any concurrent verify_ext_token between Redis purge and that
    # delete would still succeed. Setting revoked=true now closes that window.
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE ext_tokens SET revoked = true WHERE user_id = $1",
            _uuid.UUID(user["user_id"]),
        )

    redis_purge = await purge_user_redis_data(user["user_id"])
    # Invalidate every outstanding JWT for this user. Without this, a stolen
    # token (or a still-cached one on the user's other device) keeps working
    # against the now-orphaned user_id until natural expiry.
    await revoke_all_user_tokens(user["user_id"])

    # Force-disconnect any live WebSockets owned by this user. The handler
    # subscribes to this channel and closes its socket on any message — without
    # this, an already-open extension keeps streaming after delete because WS
    # auth is checked once at connect, never re-validated.
    try:
        r = await get_redis()
        await r.publish(user_kill_channel(user["user_id"]), "deleted")
    except Exception:
        pass

    # CASCADE deletes ext_tokens + token_usage via FK
    await delete_user(user["user_id"])
    return {"message": "Account deleted.", "redis_purge": redis_purge}


# ── Quota Check (for extension/CLI to verify before pipeline) ─────────────────

@router.get("/me/quota")
async def check_my_quota(user: dict = Depends(require_auth)):
    """Check if user has remaining quota."""
    has_quota = await check_quota(user["user_id"])
    usage = await get_user_usage(user["user_id"])
    return {
        "has_quota": has_quota,
        **usage,
    }
