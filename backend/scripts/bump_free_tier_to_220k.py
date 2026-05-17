"""One-off: bump existing free-tier users from the old 100k default to 220k.

Run once after deploying the 220k default. Idempotent — re-running does nothing
because the WHERE clause requires `tokens_limit = 100000`.

Reads DATABASE_URL from the environment (falls back to backend/.env via
pydantic-settings, same as the live server).

Usage:
    backend/.venv/bin/python backend/scripts/bump_free_tier_to_220k.py
    DATABASE_URL=postgresql://... python backend/scripts/bump_free_tier_to_220k.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Allow running from repo root or backend/.
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND_ROOT))

import asyncpg  # noqa: E402

OLD_LIMIT = 100_000
NEW_LIMIT = 220_000


def _resolve_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    # Fall back to the same settings the backend uses, so this script works
    # without an explicit env var when run from the repo.
    from core.config import get_settings  # noqa: WPS433
    return get_settings().database_url


async def main() -> None:
    url = _resolve_database_url()
    print(f"connecting to: {url.split('@')[-1]}")
    conn = await asyncpg.connect(url)
    try:
        before = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE plan = 'free' AND tokens_limit = $1",
            OLD_LIMIT,
        )
        print(f"free users currently at {OLD_LIMIT}: {before}")
        if before == 0:
            print("nothing to do.")
            return

        result = await conn.execute(
            "UPDATE users SET tokens_limit = $1 WHERE plan = 'free' AND tokens_limit = $2",
            NEW_LIMIT,
            OLD_LIMIT,
        )
        print(f"update result: {result}")

        after = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE plan = 'free' AND tokens_limit = $1",
            NEW_LIMIT,
        )
        print(f"free users now at {NEW_LIMIT}: {after}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
