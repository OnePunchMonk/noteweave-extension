"""
api/deps.py
===========
FastAPI dependency-injection providers.

Shared singletons (config, storage) created once at startup and injected
into route handlers via Depends().

Keeps route code clean — no manual object construction in endpoints.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, HTTPException, Query, status

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration — singleton
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_config():
    """Return the global AppConfig (cached, loaded once)."""
    from resxiv.core.config import load_config
    return load_config()


# ---------------------------------------------------------------------------
# Run Storage — singleton
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_storage():
    """Return the global RunStorage (cached, loaded once)."""
    from resxiv.core.storage import RunStorage
    cfg = get_config()
    return RunStorage(base_dir=cfg.storage.runs_dir)


# ---------------------------------------------------------------------------
# LLM Providers — created per-stage config
# ---------------------------------------------------------------------------

def get_continuation_llm():
    """Build an LLMProvider for the continuation engine."""
    from resxiv.core.llm_provider import LLMProvider
    cfg = get_config()
    return LLMProvider.from_config(cfg, cfg.continuation.llm)


def get_recommendation_llm():
    """Build an LLMProvider for the recommendation engine."""
    from resxiv.core.llm_provider import LLMProvider
    cfg = get_config()
    return LLMProvider.from_config(cfg, cfg.recommendation.llm)


# ---------------------------------------------------------------------------
# Token Authentication
# ---------------------------------------------------------------------------

async def verify_token(
    x_api_token: Optional[str] = Header(None, alias="X-API-Token"),
    token_query: Optional[str] = Query(None, alias="token"),
):
    """
    Dependency that validates the bearer token on every request.

    Accepts token via X-API-Token header OR ?token= query parameter.
    Query parameter is needed for iframe-based content (e.g. PDF preview).

    Raises 401 if the token is missing or invalid.

    Returns:
        The validated token string.
    """
    resolved_token = x_api_token or token_query
    if not resolved_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Token header",
        )

    from auth.token_manager import get_token_info
    info = get_token_info(resolved_token)

    if info is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    # Token exists but may have 0 remaining — still valid for read-only
    # Write endpoints (POST /runs, POST /runs/{id}/continue) should check
    # remaining_runs separately.
    return resolved_token


async def verify_token_with_runs(
    token: str = Depends(verify_token),
):
    """
    Stricter dependency: token must also have remaining runs.

    Use on endpoints that consume runs (new pipeline runs, continuations).
    """
    from auth.token_manager import get_token_info
    info = get_token_info(token)

    if info is None or info["remaining_runs"] <= 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No remaining runs on this token",
        )
    return token
