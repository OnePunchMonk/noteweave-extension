"""
Provider: OpenAlex — https://api.openalex.org/works

The workhorse for cross-discipline search and citation-based ranking.

Notes:
  - Abstracts ship as `abstract_inverted_index` ({word: [pos, ...]}); we
    reconstruct the plain-text abstract by reversing the index.
  - "Polite pool" via `mailto=` (no key required).
  - Filter-retry: if `is_oa=true` and/or `has_fulltext=true` returns zero,
    retry without those filters so we don't show the user empty results.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://api.openalex.org/works"
_TIMEOUT = 25.0


def _mailto() -> str:
    return os.environ.get("OPENALEX_MAILTO", "contact@noteweave.io")


def _sort_for(ctx: SearchContext) -> str:
    if ctx.sort == "top_cited":
        return "cited_by_count:desc"
    if ctx.sort == "latest":
        return "publication_date:desc"
    if ctx.sort == "new":
        return "publication_date:desc"
    return "relevance_score:desc"


def _make_filter(d: dict[str, Any]) -> str:
    parts = []
    for k, v in d.items():
        if isinstance(v, bool):
            parts.append(f"{k}:{str(v).lower()}")
        elif isinstance(v, (list, tuple)):
            parts.append(f"{k}:{'|'.join(str(x) for x in v)}")
        else:
            parts.append(f"{k}:{v}")
    return ",".join(parts)


def _reconstruct_abstract(inv_idx: Optional[dict]) -> str:
    """Rebuild abstract text from OpenAlex's inverted-index form."""
    if not inv_idx or not isinstance(inv_idx, dict):
        return ""
    positions: list[tuple[int, str]] = []
    for word, posns in inv_idx.items():
        if isinstance(posns, list):
            for p in posns:
                try:
                    positions.append((int(p), word))
                except (TypeError, ValueError):
                    continue
    positions.sort()
    return " ".join(w for _, w in positions)


def _to_uniform(work: dict) -> UniformPaper:
    doi_url = work.get("doi")  # OpenAlex stores "https://doi.org/10.xxxx"
    doi = None
    if isinstance(doi_url, str) and doi_url.startswith("https://doi.org/"):
        doi = doi_url.removeprefix("https://doi.org/")

    abstract = work.get("abstract") or _reconstruct_abstract(work.get("abstract_inverted_index"))

    authorships = work.get("authorships") or []
    authors = _authors_from_list(authorships)

    oa = work.get("open_access") or {}
    pdf_url = oa.get("oa_url") if oa.get("is_oa") else None
    primary = work.get("primary_location") or {}
    if not pdf_url:
        pdf_url = primary.get("pdf_url")

    host_url = primary.get("landing_page_url") or work.get("id")

    # Venue name from the hosting source (journal or conference proceedings)
    primary_source = primary.get("source") or {}
    venue = primary_source.get("display_name") or None

    # Category from primary concept (if present)
    concepts = work.get("concepts") or []
    category = concepts[0].get("display_name") if concepts else None

    p = empty_uniform("openalex")
    p.update({
        "title": work.get("title") or work.get("display_name") or "",
        "abstract": abstract,
        "authors": authors,
        "publication_year": work.get("publication_year"),
        "published": work.get("publication_date"),
        "doi": doi,
        "url": host_url,
        "pdf_url": pdf_url,
        "citation_count": work.get("cited_by_count") or 0,
        "category": category,
        "venue": venue,
    })
    return p


async def _fetch(params: dict) -> list[dict]:
    params = dict(params)
    params["mailto"] = _mailto()
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.get(
            _ENDPOINT, params=params,
            headers={"User-Agent": f"Noteweave/0.3 (+mailto:{_mailto()})"},
        )
        r.raise_for_status()
        data = r.json()
    return data.get("results") or []


async def search(ctx: SearchContext) -> list[UniformPaper]:
    from services.search.fusion.utils import sanitize_query_for_fulltext
    q = (ctx.query or "").strip()
    if not q and not ctx.keywords:
        # With `top_cited` + no query, return top-cited recent papers in pill's concepts.
        # For v1 we require at least some text signal.
        return []
    if not q and ctx.keywords:
        q = " ".join(ctx.keywords)
    # OpenAlex `search=` does TF-IDF over title+abstract+fulltext — boolean
    # operators are not parsed, so `OR` and venue tokens hurt the score.
    q = sanitize_query_for_fulltext(q, max_chars=120)

    params: dict[str, Any] = {
        "search": q,
        "sort": _sort_for(ctx),
        "per_page": min(ctx.per_provider, 25),
        "page": ctx.page,
    }

    filters: dict[str, Any] = {}
    if ctx.open_access_only:
        filters["is_oa"] = True
    if ctx.fulltext_only:
        filters["has_fulltext"] = True
    if ctx.year_from is not None:
        filters["from_publication_date"] = f"{ctx.year_from}-01-01"
    if ctx.year_to is not None:
        filters["to_publication_date"] = f"{ctx.year_to}-12-31"
    if filters:
        params["filter"] = _make_filter(filters)

    try:
        rows = await _fetch(params)

        # Retry without OA/fulltext filters if they zero'd us out — filters
        # are aggressive and the user would rather see broader results than
        # a blank screen.
        if not rows and (ctx.open_access_only or ctx.fulltext_only):
            relaxed = {k: v for k, v in filters.items() if k not in ("is_oa", "has_fulltext")}
            if relaxed:
                params["filter"] = _make_filter(relaxed)
            else:
                params.pop("filter", None)
            logger.info("[openalex] zero results with OA/fulltext filters; retrying relaxed")
            rows = await _fetch(params)

        return [_to_uniform(r) for r in rows][: ctx.per_provider]
    except Exception as e:
        logger.warning("[openalex] search failed: %s", e)
        return []
