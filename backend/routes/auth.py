"""
routes/auth.py — Auth endpoints.

Clerk frontend SDK handles all sign in/up/Google. Backend only:
  - Verifies tokens (Clerk JWT or extension token)
  - Receives Clerk webhooks to sync users to Supabase
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request

from core.auth import clerk_handle_webhook, AuthError

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/verify-token")
async def verify_token_endpoint(request: Request):
    """Verify a Clerk JWT or extension token. Returns user profile.
    Called by frontend on page load + by extension/CLI on startup."""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = auth_header.removeprefix("Bearer ").strip()
    try:
        from core.auth import verify_token
        user = await verify_token(token)
        from core.database import get_user_by_id
        full = await get_user_by_id(user["user_id"])
        return {
            "valid": True,
            "user_id": user["user_id"],
            "email": user["email"],
            "plan": user["plan"],
            "name": full.get("name", "") if full else "",
            "organization": full.get("organization", "") if full else "",
            "email_verified": full.get("email_verified", False) if full else False,
            "tokens_used": full.get("tokens_used", 0) if full else 0,
            "tokens_limit": full.get("tokens_limit", 0) if full else 0,
        }
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))


@router.post("/webhook/clerk")
async def clerk_webhook(request: Request):
    """Clerk webhook — syncs user.created/updated/deleted to Supabase."""
    body = await request.body()
    payload = json.loads(body)

    svix_headers = {
        "svix-id": request.headers.get("svix-id", ""),
        "svix-timestamp": request.headers.get("svix-timestamp", ""),
        "svix-signature": request.headers.get("svix-signature", ""),
    }

    try:
        await clerk_handle_webhook(payload, svix_headers)
        return {"status": "ok"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Webhook failed: {e}")
