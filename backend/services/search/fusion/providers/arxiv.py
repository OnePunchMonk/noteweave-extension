"""
Provider: arXiv — uses the arXiv Export API directly (not the `arxiv`
Python library) so we can pass the exact `search_query` + `sortBy` +
category filters fusion needs.

API docs: https://info.arxiv.org/help/api/user-manual.html

We're polite about rate limits: 3s between requests (arXiv ToS).
"""
from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://export.arxiv.org/api/query"
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}
# arXiv ToS: 3s between requests. We don't enforce strictly here because
# each user session makes few calls; enforce at the fusion-level if needed.
_TIMEOUT = 25.0


def _build_query(ctx: SearchContext) -> str:
    """Build the arXiv `search_query` param.

    Strategy:
      - If hints (category codes) present: cat:X OR cat:Y
      - If query/keywords present: AND all:"query"
      - Year filter: AND submittedDate:[YYYYMMDD0000 TO YYYYMMDD2359]
    """
    parts: list[str] = []

    # Category filter from pill hints
    if ctx.hints:
        cat_clauses = [f"cat:{c}" for c in ctx.hints if c]
        if cat_clauses:
            parts.append("(" + " OR ".join(cat_clauses) + ")")

    # Free-text: prefer keywords if given (OR'd), else query.
    # Sanitize each phrase — the LLM agent tends to send long OR-chained
    # queries with venue names like "NeurIPS ACL" appended; arXiv's `all:`
    # field treats that as one literal phrase and either returns nothing or
    # 429s after a slow scan.
    from services.search.fusion.utils import sanitize_query_for_fulltext
    phrases = ctx.keywords if ctx.keywords else ([ctx.query] if ctx.query.strip() else [])
    phrase_clauses = []
    for p in phrases:
        if not p or not p.strip():
            continue
        clean = sanitize_query_for_fulltext(p, max_chars=80)
        if clean:
            phrase_clauses.append(f'all:"{clean}"')
    if phrase_clauses:
        parts.append("(" + " OR ".join(phrase_clauses) + ")")

    # Year filter
    if ctx.year_from is not None or ctx.year_to is not None:
        frm = f"{ctx.year_from}01010000" if ctx.year_from else "190001010000"
        to = f"{ctx.year_to}12312359" if ctx.year_to else "210012312359"
        parts.append(f"submittedDate:[{frm} TO {to}]")

    if not parts:
        return ""
    return " AND ".join(parts)


def _sort_for(ctx: SearchContext) -> tuple[str, str]:
    """Return (sortBy, sortOrder) matching the requested fusion sort."""
    if ctx.sort in ("latest", "new"):
        return ("submittedDate", "descending")
    # relevance/top_cited — arxiv has no citation sort, fall back to relevance
    return ("relevance", "descending")


async def _fetch_xml(params: dict) -> str:
    qs = urlencode(params, quote_via=lambda s, *_: s)
    url = f"{_ENDPOINT}?{qs}"
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True) as client:
        r = await client.get(url, headers={"User-Agent": "Noteweave/0.3 (+mailto:contact@noteweave.io)"})
        r.raise_for_status()
        return r.text


def _parse_feed(xml_text: str) -> list[UniformPaper]:
    root = ET.fromstring(xml_text)
    papers: list[UniformPaper] = []
    for entry in root.findall("a:entry", _NS):
        title = (entry.findtext("a:title", default="", namespaces=_NS) or "").strip()
        summary = (entry.findtext("a:summary", default="", namespaces=_NS) or "").strip()
        published = entry.findtext("a:published", default="", namespaces=_NS)
        entry_id = (entry.findtext("a:id", default="", namespaces=_NS) or "").strip()
        arxiv_id = None
        if "arxiv.org/abs/" in entry_id:
            arxiv_id = entry_id.split("arxiv.org/abs/")[-1].split("v")[0]

        # Authors
        authors = []
        for a in entry.findall("a:author", _NS):
            n = a.findtext("a:name", default="", namespaces=_NS)
            if n:
                authors.append({"name": n.strip()})

        # PDF link
        pdf_url = None
        for link in entry.findall("a:link", _NS):
            if link.attrib.get("title") == "pdf":
                pdf_url = link.attrib.get("href")
                break
        if not pdf_url and arxiv_id:
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

        # DOI
        doi = entry.findtext("arxiv:doi", default=None, namespaces=_NS)

        pub_year = None
        if published and len(published) >= 4:
            try:
                pub_year = int(published[:4])
            except ValueError:
                pass

        # Primary category
        cat = None
        prim = entry.find("arxiv:primary_category", _NS)
        if prim is not None:
            cat = prim.attrib.get("term")

        p = empty_uniform("arxiv")
        p.update({
            "title": title,
            "abstract": summary,
            "authors": authors,
            "published": published or None,
            "publication_year": pub_year,
            "doi": doi,
            "arxiv_id": arxiv_id,
            "url": entry_id or None,
            "pdf_url": pdf_url,
            "category": cat,
        })
        papers.append(p)
    return papers


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = _build_query(ctx)
    if not q:
        return []
    sort_by, sort_order = _sort_for(ctx)
    start = (ctx.page - 1) * ctx.per_provider
    params = {
        "search_query": q,
        "sortBy": sort_by,
        "sortOrder": sort_order,
        "start": str(start),
        "max_results": str(ctx.per_provider),
    }
    try:
        xml_text = await _fetch_xml(params)
        return _parse_feed(xml_text)[: ctx.per_provider]
    except Exception as e:
        logger.warning("[arxiv] search failed: %s", e)
        return []
