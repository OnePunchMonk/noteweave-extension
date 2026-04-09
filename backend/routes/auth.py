"""
routes/auth.py — Authentication endpoints (Clerk-wrapped).

Frontend never touches Clerk directly — all auth goes through these endpoints.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request

from core.auth import (
    clerk_signup, clerk_login, clerk_google_redirect,
    clerk_handle_webhook, AuthError,
)
from schemas.auth import AuthRequest

router = APIRouter(prefix="/auth", tags=["auth"])


class SignupRequest(AuthRequest):
    name: str = ""
    organization: str = ""  # company name or school name


@router.post("/signup")
async def signup_endpoint(req: SignupRequest):
    """Create account via Clerk + Supabase."""
    try:
        result = await clerk_signup(req.email, req.password, req.name, req.organization)
        return result
    except AuthError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Signup failed: {e}")


@router.post("/login")
async def login_endpoint(req: AuthRequest):
    """Login via Clerk password verification."""
    try:
        result = await clerk_login(req.email, req.password)
        return result
    except AuthError as e:
        code = e.args[1] if len(e.args) > 1 else 401
        raise HTTPException(status_code=code, detail=str(e.args[0]))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Login failed: {e}")


@router.post("/google")
async def google_redirect():
    """Get Google OAuth redirect URL."""
    try:
        url = await clerk_google_redirect()
        return {"redirect_url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Google OAuth failed: {e}")


@router.post("/logout")
async def logout_endpoint():
    """Logout — client-side token deletion. No server action needed for JWT."""
    return {"message": "Logged out. Delete the token on the client side."}


@router.post("/webhook/clerk")
async def clerk_webhook(request: Request):
    """Clerk webhook receiver — user.created, user.updated, user.deleted."""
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
