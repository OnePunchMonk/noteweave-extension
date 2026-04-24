"""
Provider: HuggingFace Papers — https://huggingface.co/papers

HF exposes /api/papers for trending/latest. The search endpoint is
undocumented but `?q=...` works on their UI — we use that.
"""
from __future__ import annotations

import logging
import os

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_BASE = "https://huggingface.co/api"
_TIMEOUT = 20.0


def _headers() -> dict[str, str]:
    h = {"User-Agent": "Noteweave/0.3"}
    tok = os.environ.get("HF_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _to_uniform(entry: dict) -> UniformPaper:
    paper = entry.get("paper") if isinstance(entry.get("paper"), dict) else entry
    arxiv_id = paper.get("id") or entry.get("id")  # HF uses arXiv id as paper id

    authors = []
    for a in paper.get("authors") or []:
        n = a.get("name") if isinstance(a, dict) else a
        if n:
            authors.append({"name": str(n)})

    pub = paper.get("publishedAt")
    pub_year = None
    if pub and len(pub) >= 4:
        try:
            pub_year = int(pub[:4])
        except ValueError:
            pass

    url = f"https://huggingface.co/papers/{arxiv_id}" if arxiv_id else None
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None

    p = empty_uniform("huggingface")
    p.update({
        "title": paper.get("title") or "",
        "abstract": paper.get("summary") or "",
        "authors": authors,
        "publication_year": pub_year,
        "published": pub,
        "arxiv_id": arxiv_id,
        "url": url,
        "pdf_url": pdf_url,
        "citation_count": paper.get("upvotes") or 0,  # HF has upvotes, no citations
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = ctx.query.strip() or (" ".join(ctx.keywords) if ctx.keywords else "")
    params: dict = {}
    if q:
        params["q"] = q
    # HF's /api/papers default is trending; we can't control sort via API
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            r = await client.get(f"{_BASE}/papers", params=params, headers=_headers())
            r.raise_for_status()
            data = r.json()
        # Response is a list of paper-wrapper dicts
        items = data if isinstance(data, list) else (data.get("items") or [])
        papers = [_to_uniform(x) for x in items]

        # Client-side year filter (HF API has none)
        if ctx.year_from is not None or ctx.year_to is not None:
            from services.search.fusion.utils import filter_by_year
            papers = filter_by_year(papers, ctx.year_from, ctx.year_to)

        # Pagination (client-side since HF returns one big page)
        start = (ctx.page - 1) * ctx.per_provider
        return papers[start : start + ctx.per_provider]
    except Exception as e:
        logger.warning("[huggingface] search failed: %s", e)
        return []
