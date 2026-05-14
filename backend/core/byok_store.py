"""
core/byok_store.py — DB-backed BYOK key store with a short in-process cache.

Tables:
  - user_api_keys(user_id, provider, encrypted_key, salt, updated_at)
  - users.use_platform_keys (BOOLEAN)

Cache:
  Per-process dict keyed on user_id, TTL = 60s. Invalidated on save/clear.
  60s is short enough that toggling BYOK in the UI feels instant after
  the next chat message, but long enough that we don't hit Postgres on
  every LLM call inside a single agent loop.
"""
from __future__ import annotations

import time
import uuid
from typing import Iterable

from core.byok_context import BYOKKeys
from core.byok_crypto import decrypt, encrypt, generate_salt
from core.database import get_pool

_CACHE_TTL_S = 60.0
_cache: dict[str, tuple[float, BYOKKeys]] = {}

_VALID_PROVIDERS = ("openai", "anthropic", "s2")


def _now() -> float:
    return time.monotonic()


def invalidate(user_id: str) -> None:
    _cache.pop(user_id, None)


async def load_for_user(user_id: str) -> BYOKKeys:
    """Fetch the user's BYOK row. Returns a BYOKKeys with use_platform=True
    when no row exists (which is the safe default — backend uses env keys).
    Cached for _CACHE_TTL_S seconds.
    """
    if not user_id:
        return BYOKKeys(user_id="", use_platform=True)
    hit = _cache.get(user_id)
    now = _now()
    if hit and (now - hit[0]) < _CACHE_TTL_S:
        return hit[1]
    keys = await _load_for_user_uncached(user_id)
    _cache[user_id] = (now, keys)
    return keys


async def _load_for_user_uncached(user_id: str) -> BYOKKeys:
    pool = await get_pool()
    uid = uuid.UUID(user_id)
    async with pool.acquire() as conn:
        user_row = await conn.fetchrow(
            "SELECT use_platform_keys FROM users WHERE id = $1", uid
        )
        use_platform = True if user_row is None else bool(
            user_row["use_platform_keys"] if user_row["use_platform_keys"] is not None else True
        )
        rows = await conn.fetch(
            "SELECT provider, encrypted_key, salt FROM user_api_keys WHERE user_id = $1",
            uid,
        )

    decrypted: dict[str, str] = {}
    for r in rows:
        provider = str(r["provider"])
        try:
            decrypted[provider] = decrypt(
                bytes(r["encrypted_key"]),
                bytes(r["salt"]),
                user_id,
                provider,
            )
        except Exception:
            # Tampering, key rotation, or row mismatch — treat as missing.
            # Loud failure here would block all chat; better to fall back to
            # platform keys and let the user re-enter via Settings.
            decrypted[provider] = ""

    return BYOKKeys(
        user_id=user_id,
        openai=decrypted.get("openai", ""),
        anthropic=decrypted.get("anthropic", ""),
        s2=decrypted.get("s2", ""),
        use_platform=use_platform,
    )


async def save_for_user(
    user_id: str,
    *,
    use_platform_keys: bool,
    openai: str | None = None,
    anthropic: str | None = None,
    s2: str | None = None,
) -> BYOKKeys:
    """Upsert per-provider keys and the use_platform flag.

    A value of None means "leave as-is"; empty string means "delete this
    provider's row". Always invalidates the cache before returning.
    """
    pool = await get_pool()
    uid = uuid.UUID(user_id)

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE users SET use_platform_keys = $1 WHERE id = $2",
                bool(use_platform_keys), uid,
            )

            # Reuse existing salt if present so old rows for this user
            # remain decryptable under the same derived key.
            salt_row = await conn.fetchrow(
                "SELECT salt FROM user_api_keys WHERE user_id = $1 LIMIT 1", uid
            )
            user_salt = bytes(salt_row["salt"]) if salt_row else generate_salt()

            for provider, plaintext in (
                ("openai", openai),
                ("anthropic", anthropic),
                ("s2", s2),
            ):
                if plaintext is None:
                    continue
                if plaintext == "":
                    await conn.execute(
                        "DELETE FROM user_api_keys WHERE user_id = $1 AND provider = $2",
                        uid, provider,
                    )
                    continue
                blob = encrypt(plaintext, user_salt, user_id, provider)
                await conn.execute(
                    """
                    INSERT INTO user_api_keys (user_id, provider, encrypted_key, salt, updated_at)
                    VALUES ($1, $2, $3, $4, now())
                    ON CONFLICT (user_id, provider) DO UPDATE
                      SET encrypted_key = EXCLUDED.encrypted_key,
                          salt = EXCLUDED.salt,
                          updated_at = now()
                    """,
                    uid, provider, blob, user_salt,
                )

    invalidate(user_id)
    return await load_for_user(user_id)


async def delete_provider(user_id: str, provider: str) -> None:
    if provider not in _VALID_PROVIDERS:
        raise ValueError(f"unknown provider: {provider}")
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM user_api_keys WHERE user_id = $1 AND provider = $2",
            uuid.UUID(user_id), provider,
        )
    invalidate(user_id)


async def status_for_user(user_id: str) -> dict:
    """Return a UI-safe summary: which providers are configured (booleans
    only, never the keys), plus the use_platform_keys flag."""
    keys = await load_for_user(user_id)
    return {
        "use_platform_keys": keys.use_platform,
        "openai": bool(keys.openai),
        "anthropic": bool(keys.anthropic),
        "s2": bool(keys.s2),
    }


def valid_providers() -> Iterable[str]:
    return _VALID_PROVIDERS
