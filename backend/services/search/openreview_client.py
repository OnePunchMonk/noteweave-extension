"""OpenReview API v2 client.

Used by the paperclip router when the user names an OpenReview-hosted venue
(ICLR, NeurIPS 2023+, COLM, ARR, TMLR). Returns paper dicts in the same
shape paperclip uses so they merge cleanly into found_papers.

API docs: https://docs.openreview.net/reference/api-v2
Host: api2.openreview.net (v1 lives at api.openreview.net — different schema).
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx

log = logging.getLogger(__name__)

_API_HOST = "https://api2.openreview.net"
_TIMEOUT_S = 12.0
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 50


def _max_valid_or_year() -> int:
    """Highest OpenReview-indexed year we should query. Conferences post
    their full proceedings near year-end; for most of a calendar year the
    "current year" venueid returns 0 results (NeurIPS 2026 doesn't exist
    until Dec 2026). Treat current-year-minus-1 as the safe ceiling so a
    plan asking for "2026" still returns real papers instead of [].
    """
    from datetime import datetime
    return datetime.utcnow().year - 1


def _expand_year_for_or(venue: str | None, year: int | None) -> list[int]:
    """Given a plan's requested year (possibly future or missing), return
    the list of years to actually query.

    - Future years → fanned out to the two most-recently-indexed years.
      "NeurIPS 2026" expands to [2025, 2024].
    - Missing year with a venue → also fanned out to the last two indexed
      years. OpenReview requires a year-bearing venueid like
      `NeurIPS.cc/2024/Conference` — a bare "neurips" doesn't match
      anything and silently returns 0 papers (observed in prod).
    - Past or current-1 years → pass through unchanged.
    - No venue at all → pass through unchanged (caller decides what to do).
    """
    cap = _max_valid_or_year()
    if year is None:
        if venue:
            return [cap, cap - 1]
        return []  # no venue + no year: bare-text search, no expansion needed
    if not venue:
        return [year]
    if year > cap:
        return [cap, cap - 1]
    return [year]


# Map common venue shorthand to OpenReview venue ids. The LLM router is
# encouraged to pass canonical ids, but users (and the model) often write
# "ICLR 2024" — normalize those here so we don't miss matches.
def _normalize_venue(venue: str | None, year: int | None) -> str | None:
    if not venue:
        return None
    v = venue.strip()
    if "/" in v:
        return v  # already canonical (e.g. "ICLR.cc/2024/Conference")
    low = v.lower()
    if year is None:
        m = re.search(r"(20\d{2})", v)
        year = int(m.group(1)) if m else None
    yr = str(year) if year else ""
    if "iclr" in low and yr:
        return f"ICLR.cc/{yr}/Conference"
    if ("neurips" in low or "nips" in low) and yr:
        return f"NeurIPS.cc/{yr}/Conference"
    if "colm" in low and yr:
        return f"COLM/{yr}/Conference"
    if "tmlr" in low:
        return "TMLR"
    if ("arr" in low or "rolling" in low) and yr:
        return f"aclweb.org/ACL/ARR/{yr}"
    return v if v else None


def _note_to_paper(note: dict) -> dict:
    """Convert an OpenReview note to the shared Paper dict shape."""
    content = note.get("content") or {}

    def _val(field: str) -> str:
        v = content.get(field)
        if isinstance(v, dict):
            v = v.get("value")
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v if x)
        return (v or "").strip() if isinstance(v, str) else (str(v) if v is not None else "")

    title = _val("title")
    abstract = _val("abstract")
    authors_raw = content.get("authors")
    if isinstance(authors_raw, dict):
        authors_raw = authors_raw.get("value")
    if isinstance(authors_raw, list):
        authors = [str(a).strip() for a in authors_raw if a]
    elif isinstance(authors_raw, str):
        authors = [a.strip() for a in authors_raw.split(",") if a.strip()]
    else:
        authors = []

    note_id = note.get("id") or ""
    venue = _val("venue") or _val("venueid") or "OpenReview"
    pdate = note.get("pdate") or note.get("cdate")
    year = None
    if isinstance(pdate, (int, float)):
        # OpenReview timestamps are ms since epoch
        try:
            from datetime import datetime, timezone
            year = datetime.fromtimestamp(pdate / 1000, tz=timezone.utc).year
        except Exception:
            year = None

    return {
        "title": title,
        "authors": authors,
        "year": year,
        "abstract": abstract,
        "doi": None,
        "arxiv_id": None,
        "venue": venue,
        "source": "openreview",
        "paperclip_source": "openreview",
        "document_id": f"openreview:{note_id}",
        "url": f"https://openreview.net/forum?id={note_id}" if note_id else None,
        "pdf_url": f"https://openreview.net/pdf?id={note_id}" if note_id else None,
        "citation_count": 0,
        "score": None,
    }


async def search_openreview(
    query: str,
    *,
    venue: str | None = None,
    year: int | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict]:
    """Search OpenReview for notes matching `query`, optionally scoped to a venue.

    Returns paper dicts (Paper-shape). Errors return [] — never raises.
    """
    if not query or not query.strip():
        return []
    limit = max(1, min(_MAX_LIMIT, int(limit) or _DEFAULT_LIMIT))
    venue_id = _normalize_venue(venue, year)

    params: dict[str, Any] = {
        "term": query.strip(),
        "content": "all",
        "source": "forum",
        "group": "all",
        "limit": limit,
    }
    if venue_id:
        params["venueid"] = venue_id

    import time as _t
    t0 = _t.monotonic()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            resp = await client.get(f"{_API_HOST}/notes/search", params=params)
        if resp.status_code != 200:
            log.warning(
                "openreview.search venue=%s q=%r → HTTP %d",
                venue_id or "(all)", query[:80], resp.status_code,
            )
            return []
        data = resp.json() or {}
    except Exception as e:
        log.warning(
            "openreview.search venue=%s q=%r failed: %s: %s",
            venue_id or "(all)", query[:80], type(e).__name__, e,
        )
        return []

    notes = data.get("notes") or []
    papers = [_note_to_paper(n) for n in notes if isinstance(n, dict)]
    papers = [p for p in papers if p.get("title")]
    elapsed_ms = int((_t.monotonic() - t0) * 1000)
    log.info(
        "openreview.search venue=%s q=%r → %d papers in %dms",
        venue_id or "(all)", query[:80], len(papers), elapsed_ms,
    )
    return papers


async def fanout_openreview(plans: list[dict]) -> list[dict]:
    """Run multiple openreview plans in parallel and concat results.

    Year handling: any plan whose `year` is past _max_valid_or_year()
    (typically current_year - 1) is expanded into two sub-plans for the
    two most-recently-indexed years. Prevents the silent-zero-result
    problem where `NeurIPS.cc/<future_year>/Conference` returns []
    because the conference hasn't been held yet.
    """
    if not plans:
        return []
    expanded: list[dict] = []
    for p in plans:
        years = _expand_year_for_or(p.get("venue"), p.get("year"))
        if not years:
            # No expansion applicable — run the plan as-is (bare-text
            # search without venue/year). Lets the caller's intent flow
            # through unchanged.
            expanded.append(dict(p))
            continue
        for y in years:
            sub = dict(p)
            sub["year"] = y
            expanded.append(sub)
    if len(expanded) != len(plans):
        log.info(
            "openreview.fanout expanded %d plans → %d sub-plans (year-fallback)",
            len(plans), len(expanded),
        )
    coros = [
        search_openreview(
            (p.get("query") or "").strip(),
            venue=p.get("venue"),
            year=p.get("year"),
            limit=int(p.get("limit", _DEFAULT_LIMIT)),
        )
        for p in expanded
    ]
    results = await asyncio.gather(*coros, return_exceptions=True)
    out: list[dict] = []
    seen: set[str] = set()
    raw_total = 0
    for sub in results:
        if isinstance(sub, Exception):
            log.warning("openreview plan failed: %s", sub)
            continue
        raw_total += len(sub)
        for p in sub:
            doc_id = p.get("document_id") or ""
            if doc_id in seen:
                continue
            seen.add(doc_id)
            out.append(p)
    log.info(
        "openreview.fanout plans=%d raw_total=%d merged=%d",
        len(expanded), raw_total, len(out),
    )
    return out
