"""
Provider: ChemRxiv — routed via OpenAlex.

ChemRxiv's own public API (chemrxiv.org/engage/chemrxiv/public-api/v1) is
fronted by Cloudflare's "Just a moment..." JavaScript challenge for any
non-browser client. We cannot bypass it without a headless browser, and
even with one the arms race gets tedious.

OpenAlex mirrors all ~59K ChemRxiv works under source S4393918830 with
usable titles, inverted-index abstracts, DOIs, PDF URLs, and publication
dates. That's an adequate search surface for our use case; no local
mirror needed. DOI prefix: 10.26434/chemrxiv-*.

Everything this module does is effectively an OpenAlex call with an extra
filter pinning the source — so we delegate to the openalex provider
rather than re-implementing the HTTP layer.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional

import httpx

from services.search.fusion.normalizer import (
    UniformPaper, _authors_from_list, empty_uniform,
)
from services.search.fusion.providers.base import SearchContext
# Reuse the abstract-reconstructor + make_filter logic from openalex.py
# (we redo the HTTP call here because we need a different `search` value
# and a pinned filter; keeps openalex.py clean.)
from services.search.fusion.providers.openalex import (
    _reconstruct_abstract, _make_filter, _mailto,
)

logger = logging.getLogger(__name__)

_OPENALEX_WORKS = "https://api.openalex.org/works"
_CHEMRXIV_SOURCE_ID = "S4393918830"   # OpenAlex source ID for ChemRxiv
_TIMEOUT = 25.0


def _to_uniform(work: dict) -> UniformPaper:
    """Map an OpenAlex work into our uniform shape, tagged as chemrxiv.

    Same logic as openalex._to_uniform but we stamp `source='chemrxiv'`
    so dedupe + UI labels reflect the origin the user cares about.
    """
    doi_url = work.get("doi")
    doi = None
    if isinstance(doi_url, str) and doi_url.startswith("https://doi.org/"):
        doi = doi_url.removeprefix("https://doi.org/")

    abstract = work.get("abstract") or _reconstruct_abstract(
        work.get("abstract_inverted_index")
    )

    authors = _authors_from_list(work.get("authorships") or [])

    oa = work.get("open_access") or {}
    primary = work.get("primary_location") or {}
    pdf_url = (oa.get("oa_url") if oa.get("is_oa") else None) or primary.get("pdf_url")
    host_url = primary.get("landing_page_url") or work.get("id")

    # ChemRxiv assigns a "category" via OpenAlex concepts — keep the top one.
    concepts = work.get("concepts") or []
    category = concepts[0].get("display_name") if concepts else None

    p = empty_uniform("chemrxiv")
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
    })
    return p


def _sort_for(ctx: SearchContext) -> str:
    if ctx.sort == "top_cited":
        return "cited_by_count:desc"
    if ctx.sort in ("latest", "new"):
        return "publication_date:desc"
    return "relevance_score:desc"


async def _fetch(params: dict) -> list[dict]:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.get(
            _OPENALEX_WORKS, params=params,
            headers={"User-Agent": f"Noteweave/0.3 (+mailto:{_mailto()})"},
        )
        r.raise_for_status()
        return (r.json().get("results") or [])


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = (ctx.query or "").strip() or " ".join(ctx.keywords)
    if not q:
        return []

    # Compose the pinned source filter with any year filters the caller set
    flt: dict[str, Any] = {"primary_location.source.id": _CHEMRXIV_SOURCE_ID}
    if ctx.year_from is not None:
        flt["from_publication_date"] = f"{ctx.year_from}-01-01"
    if ctx.year_to is not None:
        flt["to_publication_date"] = f"{ctx.year_to}-12-31"

    params: dict[str, Any] = {
        "search": q,
        "sort": _sort_for(ctx),
        "per_page": min(ctx.per_provider, 25),
        "page": ctx.page,
        "filter": _make_filter(flt),
        "mailto": _mailto(),
    }

    try:
        rows = await _fetch(params)
    except Exception as e:
        logger.warning("[chemrxiv→openalex] search failed: %s", e)
        return []

    return [_to_uniform(r) for r in rows][: ctx.per_provider]
