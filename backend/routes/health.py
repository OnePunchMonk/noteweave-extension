"""
routes/health.py — Simple health-check endpoint.
"""
from fastapi import APIRouter
from core.session import sessions

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok", "active_sessions": len(sessions)}
