"""
services/search/fusion/db.py — asyncpg pool for the papers.* schema.

Reuses the existing noteweave DATABASE_URL — the papers crawl tables live
under the `papers` schema in the same database (see migration 006).
"""
from __future__ import annotations

import asyncpg

from core.database import get_pool as _get_app_pool


async def get_papers_pool() -> asyncpg.Pool:
    """Return the shared app pool.

    Papers queries share the same pool as the main app — both live in the
    noteweave database, different schemas. Keeping one pool means one
    connection-count budget and no divergent lifecycle.
    """
    return await _get_app_pool()
