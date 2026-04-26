"""
Provider: PubMed (NCBI E-utils).

Two-step: esearch → list of PMIDs, then esummary → metadata.
We skip efetch (XML abstract) by default because esummary returns a
shorter summary ("Abstract" is a separate XML call); we fall back to
OpenAlex or EuropePMC for abstracts if needed.

Rate limits: 3 req/s unauthenticated, 10 req/s with NCBI_API_KEY.
"""
from __future__ import annotations

import logging
import os

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_TIMEOUT = 20.0


def _date_range(ctx: SearchContext) -> str | None:
    if ctx.year_from is None and ctx.year_to is None:
        return None
    frm = f"{ctx.year_from}/01/01" if ctx.year_from else "1900/01/01"
    to = f"{ctx.year_to}/12/31" if ctx.year_to else "3000/12/31"
    return f"{frm}[dp]:{to}[dp]"


async def _esearch(query: str, sort: str, retmax: int, retstart: int) -> list[str]:
    params = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": retmax,
        "retstart": retstart,
        "sort": "relevance" if sort == "relevance" else "pub+date",
    }
    key = os.environ.get("NCBI_API_KEY")
    if key:
        params["api_key"] = key
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.get(f"{_BASE}/esearch.fcgi", params=params)
        r.raise_for_status()
        data = r.json()
    return (data.get("esearchresult") or {}).get("idlist") or []


async def _esummary(ids: list[str]) -> list[dict]:
    if not ids:
        return []
    params = {"db": "pubmed", "id": ",".join(ids), "retmode": "json"}
    key = os.environ.get("NCBI_API_KEY")
    if key:
        params["api_key"] = key
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        r = await client.get(f"{_BASE}/esummary.fcgi", params=params)
        r.raise_for_status()
        data = r.json()
    result = (data.get("result") or {})
    # Result map: {uids: [...], pmid: {...}, ...}
    out: list[dict] = []
    for pmid in result.get("uids") or []:
        item = result.get(pmid)
        if isinstance(item, dict):
            out.append(item)
    return out


def _to_uniform(row: dict) -> UniformPaper:
    pmid = str(row.get("uid") or "")
    doi = None
    for aid in row.get("articleids") or []:
        if aid.get("idtype") == "doi":
            doi = aid.get("value")
            break
    # Authors: [{"name": "Smith J", ...}, ...]
    authors = []
    for a in row.get("authors") or []:
        if isinstance(a, dict) and a.get("name"):
            authors.append({"name": a["name"]})

    pub_date = row.get("pubdate") or row.get("sortpubdate") or ""
    pub_year = None
    if pub_date and len(pub_date) >= 4:
        try:
            pub_year = int(pub_date[:4])
        except ValueError:
            pass

    p = empty_uniform("pubmed")
    p.update({
        "title": (row.get("title") or "").rstrip("."),
        "abstract": "",  # esummary doesn't carry abstract
        "authors": authors,
        "publication_year": pub_year,
        "published": pub_date or None,
        "doi": doi,
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None,
        "category": row.get("fulljournalname") or None,
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q_base = (ctx.query or " ".join(ctx.keywords)).strip()
    if not q_base:
        return []
    dr = _date_range(ctx)
    q = f"({q_base}) AND ({dr})" if dr else q_base
    retstart = (ctx.page - 1) * ctx.per_provider
    try:
        ids = await _esearch(q, ctx.sort, ctx.per_provider, retstart)
        rows = await _esummary(ids)
        return [_to_uniform(r) for r in rows][: ctx.per_provider]
    except Exception as e:
        logger.warning("[pubmed] search failed: %s", e)
        return []
