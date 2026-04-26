"""
services/search/fusion/utils.py — Small helpers shared by providers.

Ported from resxiv's fusion_utils.py, adapted to our uniform dict shape.
"""
from __future__ import annotations

import asyncio
from datetime import date
from typing import Any, Awaitable, Callable, Optional


def page_bounds(page: int, limit: int) -> tuple[int, int]:
    """Return (offset, limit) for a 1-indexed page."""
    page = max(1, int(page))
    limit = max(1, int(limit))
    return (page - 1) * limit, limit


def page_slice(items: list, page: int, limit: int) -> list:
    start, _ = page_bounds(page, limit)
    return items[start : start + limit]


async def gather_keywords(
    total_limit: int,
    keywords: list[str],
    fetch: Callable[[str, int], Awaitable[list]],
) -> list:
    """Fetch per keyword serially until we hit `total_limit`.

    We serialize rather than parallelize because most providers rate-limit
    aggressively per-key; hammering them in parallel trades latency for 429s.
    """
    out: list = []
    for kw in keywords:
        if len(out) >= total_limit:
            break
        remaining = total_limit - len(out)
        try:
            rows = await fetch(kw, remaining)
        except Exception:
            rows = []
        for r in rows or []:
            out.append(r)
            if len(out) >= total_limit:
                break
    return out


def _year_of(paper: dict) -> Optional[int]:
    y = paper.get("publication_year")
    if isinstance(y, int) and y > 0:
        return y
    pub = paper.get("published") or ""
    if isinstance(pub, str) and len(pub) >= 4:
        try:
            return int(pub[:4])
        except ValueError:
            return None
    return None


def filter_by_year(
    papers: list[dict],
    from_year: Optional[int],
    to_year: Optional[int],
) -> list[dict]:
    """Keep only papers whose year falls in [from_year, to_year]."""
    if from_year is None and to_year is None:
        return papers
    out = []
    for p in papers:
        y = _year_of(p)
        if y is None:
            # Drop year-unknown papers when the user explicitly asked for a range
            continue
        if from_year is not None and y < from_year:
            continue
        if to_year is not None and y > to_year:
            continue
        out.append(p)
    return out


def today_year() -> int:
    return date.today().year


async def run_with_timeout(
    coro: Awaitable[Any],
    timeout_s: float,
    label: str,
    logger,
) -> Any:
    """Wrap an awaitable with a timeout; log on miss; return None."""
    try:
        return await asyncio.wait_for(coro, timeout=timeout_s)
    except asyncio.TimeoutError:
        logger.warning("[%s] timed out after %.1fs", label, timeout_s)
        return None
    except Exception as e:
        logger.warning("[%s] failed: %s", label, e)
        return None
