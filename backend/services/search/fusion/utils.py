"""
services/search/fusion/utils.py — Small helpers shared by providers.

Ported from resxiv's fusion_utils.py, adapted to our uniform dict shape.
"""
from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Any, Awaitable, Callable, Optional


# Conference/venue tokens the LLM tends to tack on at the end of queries —
# noise to fulltext search engines, and on arXiv they trigger slow scans
# and 429s. Lowercase comparison.
_VENUE_TOKENS = {
    "neurips", "nips", "icml", "iclr", "acl", "emnlp", "naacl", "aaai",
    "ijcai", "kdd", "sigir", "cvpr", "iccv", "eccv", "siggraph", "uist",
    "chi", "fAccT", "facct", "tmlr", "jmlr", "nature", "science",
    "arxiv", "preprint",
}

_BOOLEAN_TOKENS = {"OR", "AND", "NOT"}


def sanitize_query_for_fulltext(
    raw: str,
    *,
    max_chars: int = 120,
) -> str:
    """Clean an LLM-generated query before sending to fulltext search APIs.

    LLM agents tend to write long, OR-joined "boolean" queries with venue
    names and year tokens stuffed in. Most fulltext APIs (HF, OpenAlex,
    arXiv) treat that as one big keyword bag — they don't parse boolean
    operators — so the noise dilutes the signal and the top result drifts
    to whatever-was-trending.

    We strip:
      - boolean operators (OR / AND / NOT)
      - venue names (NeurIPS, ACL, ...)
      - year tokens (2024, 2025, 2026)
      - quotes and parens
      - duplicated whitespace

    Then take the first OR-clause (LLMs put their best phrase first) up to
    `max_chars`. If the result is empty, fall back to the original.
    """
    if not raw:
        return raw
    s = raw.strip()

    # If the query has explicit OR clauses, keep just the first one — that's
    # the LLM's best guess at the intent.
    if " OR " in s:
        s = s.split(" OR ", 1)[0].strip()

    # Strip quotes, parens, and other punctuation that confuses APIs
    s = re.sub(r'["\'()]+', " ", s)
    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()

    # Drop venue names, boolean operators, year tokens
    out_words: list[str] = []
    for w in s.split():
        wl = w.lower().strip(",.;:")
        if not wl:
            continue
        if wl in _VENUE_TOKENS:
            continue
        if w in _BOOLEAN_TOKENS:
            continue
        if re.fullmatch(r"20\d{2}", wl):
            continue
        out_words.append(w)

    cleaned = " ".join(out_words).strip()
    if not cleaned:
        return raw.strip()[:max_chars]
    return cleaned[:max_chars]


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
