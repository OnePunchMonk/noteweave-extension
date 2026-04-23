"""
Provider: PubChem (NCBI PUG REST).

PubChem indexes *compounds* (not general literature). For our use case,
papers associated with a compound come via the compound → PMIDs → PubMed
summaries chain. Only run when the query looks chemical; otherwise skip
— firing PubChem on every search dilutes results.
"""
from __future__ import annotations

import logging
import os
import re

import httpx

from services.search.fusion.normalizer import UniformPaper, empty_uniform
from services.search.fusion.providers.base import SearchContext
from services.search.fusion.providers.pubmed import _esummary  # reuse

logger = logging.getLogger(__name__)

_BASE = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
_TIMEOUT = 20.0


_CHEM_HINT_RE = re.compile(
    r"\b(aspirin|ibuprofen|benzene|toluene|sodium|chloride|acetate|methyl|ethyl|"
    r"propyl|hydrochloride|sulfate|sulphate|amine|ester|ketone|aldehyde|"
    r"nitrate|phosphate|oxide|hydroxide|peroxide|alcohol|"
    r"glucose|fructose|caffeine|nicotine|cholesterol|dopamine|serotonin|"
    r"CO2|H2O|NaCl|ATP|ADP|GTP|DNA|RNA|NADH|FADH|NaOH|KOH|HCl|H2SO4)\b"
    r"|[A-Za-z]{2,}\d+|\d+[A-Za-z]{2,}",   # e.g. C60, 5-HTP, etc.
    re.I,
)


def _looks_chemical(text: str) -> bool:
    """True if the query names a specific compound.

    PubChem indexes compounds; a query like 'photocatalysis' is a concept,
    not a compound. Calling /compound/name/<concept>/cids returns 404 —
    better to skip than spam the API.
    """
    return bool(_CHEM_HINT_RE.search(text or ""))


async def _compound_to_pmids(compound: str, limit: int) -> list[str]:
    """compound_name → CID → PMIDs via the compound's PubMed xref."""
    params_key = {}
    if (k := os.environ.get("NCBI_API_KEY")):
        params_key["api_key"] = k
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        # Name → CIDs
        r = await client.get(
            f"{_BASE}/compound/name/{compound}/cids/JSON",
            params=params_key,
        )
        if r.status_code != 200:
            return []
        cids = ((r.json().get("IdentifierList") or {}).get("CID") or [])[:1]
        if not cids:
            return []
        # CID → PMIDs (assaypmid xref)
        r2 = await client.get(
            f"{_BASE}/compound/cid/{cids[0]}/xrefs/PubMedID/JSON",
            params=params_key,
        )
        if r2.status_code != 200:
            return []
        info = ((r2.json().get("InformationList") or {}).get("Information") or [{}])[0]
        return [str(x) for x in (info.get("PubMedID") or [])][:limit]


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = ctx.query.strip() or (" ".join(ctx.keywords) if ctx.keywords else "")
    if not q:
        return []
    # Gate: PubChem's /compound/name endpoint requires an actual compound
    # name. Queries like "photocatalysis" are concepts — skip them quietly
    # rather than 404-spam the API.
    if not _looks_chemical(q):
        logger.info("[pubchem] skipping: query %r is not a compound name", q[:80])
        return []

    try:
        pmids = await _compound_to_pmids(q, ctx.per_provider * 3)
        if not pmids:
            return []
        rows = await _esummary(pmids)
    except Exception as e:
        logger.warning("[pubchem] search failed: %s", e)
        return []

    # Reuse pubmed normalizer
    from services.search.fusion.providers.pubmed import _to_uniform as _pmuniform
    papers: list[UniformPaper] = []
    for row in rows:
        p = _pmuniform(row)
        p["source"] = "pubchem"
        papers.append(p)

    # Client-side year filter
    if ctx.year_from is not None or ctx.year_to is not None:
        from services.search.fusion.utils import filter_by_year
        papers = filter_by_year(papers, ctx.year_from, ctx.year_to)

    return papers[: ctx.per_provider]
