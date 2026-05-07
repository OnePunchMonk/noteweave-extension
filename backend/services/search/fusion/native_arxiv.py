"""
Native arXiv hybrid search → UniformPaper list.

Wraps the local Elasticsearch + Qdrant hybrid retriever (BM25 + MiniLM
embeddings, fused via Reciprocal Rank Fusion) and returns results in
fusion's UniformPaper shape.

Why this exists: the live arXiv API rate-limits aggressively under agent
fan-out load and doesn't provide vector similarity. Our local ES + Qdrant
indices give us the same arXiv corpus with strong hybrid retrieval and
zero rate-limits. Used as the always-available fallback when gemini's
grounded search is empty/timed out.

The actual implementation lives in /home/yashwardhan/code/Baseline testing/
native_search/. We import it via sys.path mutation because the package is
not installed via pip — the eval treats it as a sibling repo.

Env:
  NW_NATIVE_SEARCH_PATH (default "/home/yashwardhan/code/Baseline testing")
  NW_ARXIV_ES_HOST      (default "http://localhost:9200")
  NW_QDRANT_HOST        (default "localhost")
  NW_QDRANT_PORT        (default "6333")
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from pathlib import Path

from services.search.fusion.normalizer import UniformPaper, empty_uniform

logger = logging.getLogger(__name__)


_NATIVE_PATH = Path(os.environ.get(
    "NW_NATIVE_SEARCH_PATH", "/home/yashwardhan/code/Baseline testing"
))


def _ensure_path() -> None:
    sp = str(_NATIVE_PATH)
    if sp not in sys.path:
        sys.path.insert(0, sp)


def _to_uniform(r) -> UniformPaper:
    """Map a native_search SearchResult to UniformPaper."""
    arxiv_id = r.arxiv_id
    doi = r.doi if r.doi and r.doi != "NULL" else None

    # Authors come as list[dict] or list[str] depending on ES doc shape
    authors_raw = r.authors or []
    if authors_raw and isinstance(authors_raw[0], str):
        authors = [{"name": a} for a in authors_raw if a]
    else:
        authors = [a for a in authors_raw if isinstance(a, dict) and a.get("name")]

    updated = r.updated or ""
    pub_year = None
    if updated and len(updated) >= 4:
        try:
            pub_year = int(updated[:4])
        except ValueError:
            pass

    cats = r.categories or []
    primary_cat = cats[0] if cats else None

    p = empty_uniform("native")
    p.update({
        "title": (r.title or "").strip(),
        "abstract": (r.abstract or "").strip(),
        "authors": authors,
        "published": updated or None,
        "publication_year": pub_year,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None,
        "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None,
        "citation_count": 0,  # not available — local index has no cites
        "venue": (r.journal_ref or None),
        "category": primary_cat,
    })
    return p


def _sync_search(query: str, top_k: int) -> list[UniformPaper]:
    _ensure_path()
    try:
        from native_search import search as ns_module  # type: ignore
    except ImportError:
        logger.warning("[native] native_search not importable from %s; skipping", _NATIVE_PATH)
        return []

    try:
        results = ns_module.search(query, top_k=top_k)
    except Exception as e:
        logger.warning("[native] search failed: %s", e)
        return []

    return [_to_uniform(r) for r in results]


async def search(query: str, top_k: int = 10) -> list[UniformPaper]:
    """Async wrapper — runs hybrid ES+Qdrant search in a thread."""
    if not query.strip():
        return []
    t0 = time.monotonic()
    out = await asyncio.to_thread(_sync_search, query, top_k)
    dt_ms = int((time.monotonic() - t0) * 1000)
    logger.info("[native] returned %d papers in %dms", len(out), dt_ms)
    return out
