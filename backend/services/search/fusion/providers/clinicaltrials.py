"""
Provider: ClinicalTrials.gov (v2 API).

Indexes trials, not papers. Useful for clinical pills (`clinical_medicine`,
`pharmacology_drug_development`, `public_health`, `cancer_oncology`).

Docs: https://clinicaltrials.gov/data-api/api

NOTE: We use `aiohttp` (not httpx) because clinicaltrials.gov's WAF
fingerprints httpx's TLS ClientHello and 403s it. aiohttp's ClientHello
passes the filter. Curl also passes. This is not something we can fix
with headers — switching client libs is the shortest path.
"""
from __future__ import annotations

import logging

import aiohttp

from services.search.fusion.normalizer import UniformPaper, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://clinicaltrials.gov/api/v2/studies"
_TIMEOUT_S = 25.0


def _to_uniform(study: dict) -> UniformPaper:
    proto = (study.get("protocolSection") or {})
    ident = (proto.get("identificationModule") or {})
    status = (proto.get("statusModule") or {})
    design = (proto.get("designModule") or {})
    desc = (proto.get("descriptionModule") or {})
    sponsor = (proto.get("sponsorCollaboratorsModule") or {})

    nct_id = ident.get("nctId") or ""
    title = ident.get("briefTitle") or ident.get("officialTitle") or ""
    abstract = desc.get("briefSummary") or ""

    # Sponsor as sole "author" for display
    lead = (sponsor.get("leadSponsor") or {}).get("name")
    authors = [{"name": lead}] if lead else []

    start_date = (status.get("startDateStruct") or {}).get("date") or ""
    pub_year = None
    if start_date and len(start_date) >= 4:
        try:
            pub_year = int(start_date[:4])
        except ValueError:
            pass

    p = empty_uniform("clinicaltrials")
    p.update({
        "title": title,
        "abstract": abstract,
        "authors": authors,
        "publication_year": pub_year,
        "published": start_date or None,
        "url": f"https://clinicaltrials.gov/study/{nct_id}" if nct_id else None,
        "category": (design.get("studyType") or None),
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = ctx.query.strip() or (" ".join(ctx.keywords) if ctx.keywords else "")
    if not q:
        return []
    params = {
        "query.term": q,
        "pageSize": str(min(ctx.per_provider, 100)),
        "format": "json",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
        # NOTE: clinicaltrials.gov's WAF 403s any custom User-Agent (including
        # browser-like UAs). Surprisingly, aiohttp's default (Python/…
        # aiohttp/…) passes. Do not set a custom UA here.
        async with aiohttp.ClientSession(
            timeout=timeout,
            headers={"Accept": "application/json"},
        ) as session:
            async with session.get(_ENDPOINT, params=params) as r:
                if r.status in (403, 429):
                    logger.info("[clinicaltrials] %d (likely bot-filter); skipping", r.status)
                    return []
                r.raise_for_status()
                data = await r.json()
        studies = data.get("studies") or []
        papers = [_to_uniform(x) for x in studies]
        if ctx.year_from is not None or ctx.year_to is not None:
            from services.search.fusion.utils import filter_by_year
            papers = filter_by_year(papers, ctx.year_from, ctx.year_to)
        return papers[: ctx.per_provider]
    except Exception as e:
        logger.warning("[clinicaltrials] search failed: %s", e)
        return []
