"""
routes/auth.py — Authentication endpoints.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core.auth import signup, login, AuthError

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthRequest(BaseModel):
    email: str
    password: str


@router.post("/signup")
async def signup_endpoint(req: AuthRequest):
    try:
        result = signup(req.email, req.password)
        return result
    except AuthError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/login")
async def login_endpoint(req: AuthRequest):
    try:
        result = login(req.email, req.password)
        return result
    except AuthError as e:
        code = e.args[1] if len(e.args) > 1 else 401
        raise HTTPException(status_code=code, detail=str(e.args[0]))
