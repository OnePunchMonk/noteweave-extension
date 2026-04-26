"""
Provider: Europe PMC — https://europepmc.org/RestfulWebService

Docs: https://europepmc.org/docs/EBI_Europe_PMC_Web_Service_Reference.pdf
One call returns JSON with title/abstract/authors/DOI/pmcid.

Covers biomedical literature beyond PubMed, including preprint integrations.
"""
from __future__ import annotations

import logging

import httpx

from services.search.fusion.normalizer import UniformPaper, _authors_from_list, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_TIMEOUT = 25.0


def _build_query(ctx: SearchContext) -> str:
    q = ctx.query.strip() or (" ".join(ctx.keywords) if ctx.keywords else "")
    if not q:
        return ""
    parts = [q]
    if ctx.year_from is not None:
        parts.append(f"PUB_YEAR:[{ctx.year_from} TO {ctx.year_to or '3000'}]")
    elif ctx.year_to is not None:
        parts.append(f"PUB_YEAR:[1900 TO {ctx.year_to}]")
    return " AND ".join(f"({p})" for p in parts)


def _to_uniform(r: dict) -> UniformPaper:
    doi = r.get("doi")
    pmid = r.get("pmid")
    pmcid = r.get("pmcid")

    # Authors is a string like "Smith J, Jones A, ..."
    authors_str = r.get("authorString") or ""
    authors = [{"name": n.strip()} for n in authors_str.split(",") if n.strip()]

    pub_year = r.get("pubYear")
    try:
        pub_year = int(pub_year) if pub_year else None
    except (TypeError, ValueError):
        pub_year = None

    # URL preference: PMC > PubMed > DOI
    url = None
    if pmcid:
        url = f"https://europepmc.org/article/PMC/{pmcid}"
    elif pmid:
        url = f"https://europepmc.org/article/MED/{pmid}"
    elif doi:
        url = f"https://doi.org/{doi}"

    # PDF URL only reliable for open-access PMC articles
    pdf_url = None
    if pmcid:
        pdf_url = f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf"

    p = empty_uniform("europepmc")
    p.update({
        "title": r.get("title") or "",
        "abstract": r.get("abstractText") or "",
        "authors": authors,
        "publication_year": pub_year,
        "published": r.get("firstPublicationDate") or r.get("pubYear"),
        "doi": doi,
        "url": url,
        "pdf_url": pdf_url,
        "citation_count": r.get("citedByCount") or 0,
        "category": r.get("pubType"),
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = _build_query(ctx)
    if not q:
        return []
    params = {
        "query": q,
        "format": "json",
        "pageSize": min(ctx.per_provider, 100),
        "resultType": "core",
        "sort": "CITED desc" if ctx.sort == "top_cited" else (
            "FIRST_PDATE_D desc" if ctx.sort in ("latest", "new") else ""
        ),
        "cursorMark": "*" if ctx.page == 1 else "",  # page > 1 requires tracking cursor; v1 supports page 1
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            r = await client.get(_ENDPOINT, params=params)
            r.raise_for_status()
            data = r.json()
        results = (data.get("resultList") or {}).get("result") or []
        return [_to_uniform(x) for x in results][: ctx.per_provider]
    except Exception as e:
        logger.warning("[europepmc] search failed: %s", e)
        return []
