"""
Provider: Semantic Scholar (S2) — async httpx client.

Docs: https://api.semanticscholar.org/api-docs/graph
Rate limits: 1 req/s unauthenticated, higher with `S2_API_KEY` env var.

S2 supports year range filters and open-access filters natively via
query params. No pagination here — one call returns up to 100 results.
"""
from __future__ import annotations

import asyncio
import logging
import os

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://api.semanticscholar.org/graph/v1/paper/search"
_FIELDS = (
    "paperId,title,abstract,year,authors,citationCount,"
    "externalIds,openAccessPdf,isOpenAccess,venue,publicationDate"
)
_TIMEOUT = 30.0


def _year_param(ctx: SearchContext) -> str | None:
    if ctx.year_from is not None and ctx.year_to is not None:
        return f"{ctx.year_from}-{ctx.year_to}"
    if ctx.year_from is not None:
        return f"{ctx.year_from}-"
    if ctx.year_to is not None:
        return f"-{ctx.year_to}"
    return None


def _to_uniform(row: dict) -> UniformPaper:
    ext = row.get("externalIds") or {}
    arxiv_id = ext.get("ArXiv")
    doi = ext.get("DOI")
    oa_pdf = (row.get("openAccessPdf") or {}).get("url")

    p = empty_uniform("s2")
    p.update({
        "title": row.get("title") or "",
        "abstract": row.get("abstract") or "",
        "authors": _authors_from_list(row.get("authors") or []),
        "publication_year": row.get("year"),
        "published": row.get("publicationDate") or (str(row.get("year")) if row.get("year") else None),
        "doi": doi,
        "arxiv_id": arxiv_id,
        "url": f"https://www.semanticscholar.org/paper/{row.get('paperId')}" if row.get("paperId") else None,
        "pdf_url": oa_pdf,
        "citation_count": row.get("citationCount") or 0,
        "venue": row.get("venue") or None,
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    if not ctx.query.strip() and not ctx.keywords:
        return []
    q = ctx.query.strip() or " ".join(ctx.keywords)
    # Venue/conference filter: S2 has no native venue param, but appending the
    # venue name to the query strongly biases results toward that venue.
    if getattr(ctx, "venue", None):
        q = f"{q} {ctx.venue}"
    params = {
        "query": q,
        "limit": min(ctx.per_provider, 100),
        "fields": _FIELDS,
    }
    year = _year_param(ctx)
    if year:
        params["year"] = year
    if ctx.open_access_only:
        params["openAccessPdf"] = ""  # S2 uses the presence of the key as the flag

    headers = {"User-Agent": "Noteweave/0.3 (+mailto:contact@noteweave.io)"}
    api_key = os.environ.get("S2_API_KEY", "")
    if api_key:
        headers["x-api-key"] = api_key

    # Retry on 429 with exponential backoff. S2's rate limit is 1 req/s with
    # an API key, and bursty agent activity routinely trips it. Without a
    # retry, fusion silently loses S2's citation/venue enrichment for every
    # collided query — which makes downstream dedupe think arXiv is the only
    # source. 4 attempts with backoff 0.5/1.5/3.5/7.5s = ~13s worst case.
    backoffs = [0.5, 1.5, 3.5, 7.5]
    last_error: Exception | None = None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            for attempt, wait in enumerate(backoffs):
                try:
                    r = await client.get(_ENDPOINT, params=params, headers=headers)
                except Exception as e:
                    last_error = e
                    break  # network errors aren't worth retrying within one search
                if r.status_code == 429:
                    if attempt < len(backoffs) - 1:
                        logger.info("[s2] 429 on attempt %d, sleeping %.1fs", attempt + 1, wait)
                        await asyncio.sleep(wait)
                        continue
                    logger.warning("[s2] still 429 after %d attempts; giving up", len(backoffs))
                    return []
                try:
                    r.raise_for_status()
                except Exception as e:
                    last_error = e
                    break
                data = r.json()
                items = data.get("data") or []
                return [_to_uniform(x) for x in items][: ctx.per_provider]
    except Exception as e:
        last_error = e

    if last_error is not None:
        logger.warning("[s2] search failed: %s", last_error)
    return []
