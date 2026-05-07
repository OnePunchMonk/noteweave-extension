"""
Provider: arXiv — queries local Elasticsearch `arxiv_papers` index.

Originally hit the public arXiv Export API at export.arxiv.org. Switched
to local ES because the public API rate-limits aggressively (429s under
agent fan-out load) and we already have the full corpus indexed locally
with a synonym-aware BM25 analyzer.

Index expected at:
  - ES_HOST (default http://localhost:9200)
  - index "arxiv_papers" with fields: arxiv_id, title, abstract, authors,
    categories, doi, journal_ref, updated.

If ES is unreachable, returns [] silently — fusion handles missing
providers gracefully.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from services.search.fusion.normalizer import UniformPaper, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ES_HOST = os.environ.get("NW_ARXIV_ES_HOST", "http://localhost:9200")
_ES_INDEX = os.environ.get("NW_ARXIV_ES_INDEX", "arxiv_papers")
_ES_TIMEOUT = 10.0


# ── Lazy ES client (singleton) ────────────────────────────────────────────────
_CLIENT: Any = None


def _get_client():
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    try:
        from elasticsearch import Elasticsearch
    except ImportError:
        logger.warning("[arxiv] elasticsearch package not installed; provider disabled")
        _CLIENT = False
        return _CLIENT
    try:
        _CLIENT = Elasticsearch(_ES_HOST, request_timeout=_ES_TIMEOUT)
        # Lightweight sanity check
        if not _CLIENT.ping():
            logger.warning("[arxiv] ES ping failed at %s; provider disabled", _ES_HOST)
            _CLIENT = False
    except Exception as e:
        logger.warning("[arxiv] ES connect failed: %s; provider disabled", e)
        _CLIENT = False
    return _CLIENT


# ── Query construction ────────────────────────────────────────────────────────

def _build_es_query(ctx: SearchContext) -> dict:
    """
    Build an ES bool query from the SearchContext.

    Match strategy:
      - multi_match across title^3 + abstract on the query/keywords
      - filter by categories (from pill hints)
      - filter by submittedDate range
    """
    must: list[dict] = []
    filt: list[dict] = []

    # Free-text search
    text = (ctx.query or "").strip()
    if not text and ctx.keywords:
        text = " ".join(k for k in ctx.keywords if k)
    if text:
        # Use a should-bool so the canonical multi_match still runs for
        # broad recall, but a match_phrase on title gets a heavy boost
        # when the query happens to be a literal paper title. For random
        # research queries (e.g. "vision transformer image classification")
        # the match_phrase clause contributes 0 because no doc has that
        # exact phrase as a title — so this is a free win for title
        # lookups and a no-op for everything else.
        must.append({
            "bool": {
                "should": [
                    {"match_phrase": {"title": {"query": text, "boost": 10.0}}},
                    {"multi_match": {
                        "query": text,
                        "fields": ["title^3", "abstract"],
                        "type": "best_fields",
                        "operator": "or",
                    }},
                ],
                "minimum_should_match": 1,
            }
        })

    # Categories: pill hints map to arxiv category codes (cs.AI, cs.LG, etc.)
    if ctx.hints:
        cats = [c for c in ctx.hints if c]
        if cats:
            filt.append({"terms": {"categories": cats}})

    # Year range — `updated` is the most useful date field on the index
    if ctx.year_from is not None or ctx.year_to is not None:
        rng: dict[str, str] = {}
        if ctx.year_from is not None:
            rng["gte"] = f"{ctx.year_from}-01-01"
        if ctx.year_to is not None:
            rng["lte"] = f"{ctx.year_to}-12-31"
        filt.append({"range": {"updated": rng}})

    if not must and not filt:
        return {"match_all": {}}

    return {
        "bool": {
            "must": must or [{"match_all": {}}],
            "filter": filt,
        }
    }


def _sort_for(ctx: SearchContext) -> list:
    """Map fusion sort modes to ES sort clauses."""
    if ctx.sort in ("latest", "new"):
        return [{"updated": {"order": "desc", "missing": "_last"}}, "_score"]
    # relevance / top_cited (no citation field on this index, fall back to relevance)
    return ["_score", {"updated": {"order": "desc", "missing": "_last"}}]


# ── Result mapping ────────────────────────────────────────────────────────────

def _to_uniform(hit: dict) -> UniformPaper:
    src = hit.get("_source", {}) or {}
    arxiv_id = src.get("arxiv_id")
    doi = src.get("doi") or None
    if doi == "NULL":
        doi = None

    authors_raw = src.get("authors") or []
    if authors_raw and isinstance(authors_raw[0], str):
        authors = [{"name": a} for a in authors_raw if a]
    else:
        authors = [a for a in authors_raw if isinstance(a, dict) and a.get("name")]

    updated = src.get("updated") or ""
    pub_year = None
    if updated and len(updated) >= 4:
        try:
            pub_year = int(updated[:4])
        except ValueError:
            pass

    cats = src.get("categories") or []
    primary_cat = cats[0] if cats else None

    # Venue + citation_count come from the s2_enrich cron when present.
    # Fall back to journal_ref (the original arxiv-source venue field).
    venue = src.get("venue") or src.get("journal_ref") or None
    citation_count = src.get("citation_count") or 0

    p = empty_uniform("arxiv")
    p.update({
        "title": (src.get("title") or "").strip(),
        "abstract": (src.get("abstract") or "").strip(),
        "authors": authors,
        "published": updated or None,
        "publication_year": pub_year,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None,
        "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None,
        "category": primary_cat,
        "venue": venue,
        "citation_count": citation_count,
    })
    return p


# ── Public search ─────────────────────────────────────────────────────────────

def _search_sync(ctx: SearchContext) -> list[UniformPaper]:
    es = _get_client()
    if not es:
        return []

    query = _build_es_query(ctx)
    body = {
        "query": query,
        "sort": _sort_for(ctx),
        "size": min(max(ctx.per_provider, 1), 100),
        "from": max((ctx.page - 1) * ctx.per_provider, 0),
        "_source": [
            "arxiv_id", "title", "abstract", "authors",
            "categories", "doi", "journal_ref", "updated",
            "venue", "citation_count",
        ],
    }
    try:
        resp = es.search(index=_ES_INDEX, body=body)
    except Exception as e:
        logger.warning("[arxiv] ES search failed: %s", e)
        return []

    hits = (resp.get("hits") or {}).get("hits") or []
    return [_to_uniform(h) for h in hits][: ctx.per_provider]


async def search(ctx: SearchContext) -> list[UniformPaper]:
    """Async-friendly wrapper — runs ES search in a thread to keep the
    asyncio event loop unblocked. ES client is sync-only by default."""
    return await asyncio.to_thread(_search_sync, ctx)
