"""
routes/_deps.py — Shared FastAPI dependencies.
"""
from __future__ import annotations

from fastapi import Header, HTTPException

from core.auth import verify_token, AuthError


async def require_auth(authorization: str = Header(...)) -> dict:
    """Extract and verify Bearer token. Returns user payload."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        return verify_token(token)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
