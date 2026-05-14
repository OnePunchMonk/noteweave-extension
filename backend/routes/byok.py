"""
routes/byok.py — BYOK (Bring Your Own Key) settings endpoints.

Endpoints:
  GET    /api/byok            -> {use_platform_keys, openai, anthropic, s2}  (booleans only)
  POST   /api/byok            -> upsert keys + use_platform_keys flag
  DELETE /api/byok/{provider} -> remove one provider's key

Keys are never returned to the client after upsert — only presence
booleans. Validation happens implicitly on the next LLM call: if the
stored key is invalid the agent run emits a `byok_invalid_key` event
and the extension shows a popup.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.byok_store import (
    delete_provider,
    save_for_user,
    status_for_user,
    valid_providers,
)
from routes._deps import require_auth

router = APIRouter(prefix="/api/byok", tags=["byok"])


class ByokUpsert(BaseModel):
    use_platform_keys: bool = Field(
        default=True,
        description="When True the backend ignores BYOK rows and uses server env keys.",
    )
    # None = leave existing row as-is. Empty string = delete this provider.
    # Non-empty string = store/replace this provider's key.
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    s2_api_key: str | None = None


@router.get("")
async def get_byok_status(user: dict = Depends(require_auth)):
    return await status_for_user(user["user_id"])


@router.post("")
async def save_byok(payload: ByokUpsert, user: dict = Depends(require_auth)):
    keys = await save_for_user(
        user["user_id"],
        use_platform_keys=payload.use_platform_keys,
        openai=payload.openai_api_key,
        anthropic=payload.anthropic_api_key,
        s2=payload.s2_api_key,
    )
    return {
        "use_platform_keys": keys.use_platform,
        "openai": bool(keys.openai),
        "anthropic": bool(keys.anthropic),
        "s2": bool(keys.s2),
    }


@router.delete("/{provider}")
async def delete_byok(provider: str, user: dict = Depends(require_auth)):
    if provider not in valid_providers():
        raise HTTPException(
            status_code=400,
            detail=f"unknown provider {provider!r}; expected one of {list(valid_providers())}",
        )
    await delete_provider(user["user_id"], provider)
    return await status_for_user(user["user_id"])
