"""
services/search/fusion/fusion.py — Top-level orchestrator.

Reads a pill config → derives provider list + hints → fans out parallel
provider calls (each wrapped in a timeout) → dedupes → optionally reranks.

Provider list comes from the pill's `providers:` map:
    openalex: "*"              → include OpenAlex, no topic filter
    arxiv: ["cs.AI", "cs.LG"]  → include arXiv with category hints
    biorxiv: ["bioinformatics"] → include bioRxiv scoped to category
    pubmed: []                 → include PubMed (empty list = run w/ no hints)
    missing key                → skip provider
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from services.search.fusion.dedupe import dedupe_papers
from services.search.fusion.normalizer import UniformPaper
from services.search.fusion.pills import providers_for, resolve_pill
from services.search.fusion.providers import SearchContext
from services.search.fusion.providers import (
    arxiv as _arxiv,
    biorxiv as _biorxiv,
    chemrxiv as _chemrxiv,
    clinicaltrials as _ct,
    europepmc as _epmc,
    huggingface as _hf,
    isrctn as _isrctn,
    medrxiv as _medrxiv,
    openalex as _openalex,
    pubchem as _pubchem,
    pubmed as _pubmed,
    s2 as _s2,
)
from services.search.fusion.utils import filter_by_year, run_with_timeout

logger = logging.getLogger(__name__)

# Per-provider hard timeout (seconds). If a provider hangs, we drop its
# results and return whatever the fast ones produced.
_TIMEOUTS = {
    "biorxiv":        8.0,   # local DB
    "medrxiv":        8.0,
    "s2":            12.0,
    "arxiv":         25.0,
    "openalex":      15.0,
    "pubmed":        15.0,
    "europepmc":     15.0,
    "chemrxiv":      15.0,
    "pubchem":       15.0,
    "huggingface":   10.0,
    "clinicaltrials": 15.0,
    "isrctn":        15.0,
}

_PROVIDER_MODULES = {
    "arxiv": _arxiv,
    "biorxiv": _biorxiv,
    "chemrxiv": _chemrxiv,
    "clinicaltrials": _ct,
    "europepmc": _epmc,
    "huggingface": _hf,
    "isrctn": _isrctn,
    "medrxiv": _medrxiv,
    "openalex": _openalex,
    "pubchem": _pubchem,
    "pubmed": _pubmed,
    "s2": _s2,
}


def _hints_for(raw: Any) -> list[str]:
    """Normalize pill-provider hints. '*' means include-no-filter → []."""
    if raw is None:
        return []
    if raw == "*":
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw if isinstance(x, (str, int)) and str(x).strip()]
    return []


async def _run_one(provider: str, ctx: SearchContext) -> list[UniformPaper]:
    mod = _PROVIDER_MODULES.get(provider)
    if mod is None:
        return []
    t0 = time.monotonic()
    timeout = _TIMEOUTS.get(provider, 15.0)
    result = await run_with_timeout(mod.search(ctx), timeout, f"fusion:{provider}", logger)
    dt_ms = int((time.monotonic() - t0) * 1000)
    n = len(result or [])
    logger.info("[fusion:%s] returned %d papers in %dms", provider, n, dt_ms)
    return result or []


async def fusion_search(
    *,
    pill: str = "general",
    query: str = "",
    keywords: Optional[list[str]] = None,
    sort: str = "relevance",
    per_provider: int = 10,
    page: int = 1,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    open_access_only: bool = False,
    fulltext_only: bool = False,
    providers_filter: Optional[list[str]] = None,
    venue: Optional[str] = None,
) -> list[UniformPaper]:
    """Fan out across providers selected by `pill`, return deduped papers.

    Args:
        pill:              Pill key (see pills.yaml). Falls back to 'general'.
        query:             Free-text query (primary signal).
        keywords:          Optional list of keyword phrases (OR-combined).
        sort:              relevance | latest | top_cited | new.
        per_provider:      Cap per provider before dedupe (default 10).
        page:              1-indexed.
        year_from/to:      Inclusive year range filter.
        open_access_only:  Only papers OpenAlex flags as OA (retry relaxes if zero).
        fulltext_only:     OpenAlex only. Relaxed on zero results.
        providers_filter:  If set, only run these providers (subset of pill).
        venue:             Conference/journal name hint (e.g. "NeurIPS", "CVPR 2023").
                           When set, S2 runs first (awaited) with a boosted per_provider
                           cap, then all other providers run in parallel. S2 appends the
                           venue name to its query for strong venue-biased results.

    Returns:
        Deduped list of UniformPaper dicts. Order preserves first-seen.
    """
    pill_obj = resolve_pill(pill) or {}
    pill_key = pill_obj.get("key", "general")

    # Derive provider schedule from pill.
    # S2 is ALWAYS included (resxiv doesn't list it — they used OpenAlex in
    # its place — but we have it and it complements OpenAlex well, especially
    # for citation counts on non-OpenAlex-indexed preprints).
    provs_map = dict(providers_for(pill_key))
    provs_map.setdefault("s2", [])
    # HuggingFace adds trending AI papers; include it for AI/CS/DS pills.
    if pill_key in ("artificial_intelligence", "computer_science", "data_science"):
        provs_map.setdefault("huggingface", [])
    # EuropePMC covers biomed literature well beyond PubMed alone. Include
    # it whenever the pill already covers biomedical territory.
    _BIOMED_PILLS = {
        "general",
        "molecular_cellular_biology", "systems_biology", "neuroscience_cognition",
        "immunology_microbiology", "cancer_oncology", "ecology_evolution",
        "clinical_medicine", "mental_health", "public_health",
        "pharmacology_drug_development",
    }
    if pill_key in _BIOMED_PILLS:
        provs_map.setdefault("europepmc", [])
    # Trial registries for the obvious clinical pills.
    _TRIAL_PILLS = {
        "clinical_medicine", "pharmacology_drug_development",
        "public_health", "cancer_oncology", "mental_health",
    }
    if pill_key in _TRIAL_PILLS:
        provs_map.setdefault("clinicaltrials", [])
        provs_map.setdefault("isrctn", [])
    schedule: list[tuple[str, list[str]]] = []
    for prov_name in _PROVIDER_MODULES.keys():
        if prov_name not in provs_map:
            continue
        if providers_filter and prov_name not in providers_filter:
            continue
        schedule.append((prov_name, _hints_for(provs_map[prov_name])))

    if not schedule:
        # Fall back to 'general' if the pill has no providers mapped
        logger.info("[fusion] pill '%s' has no providers; falling back to general", pill_key)
        provs_map = providers_for("general")
        schedule = [
            (p, _hints_for(provs_map[p])) for p in _PROVIDER_MODULES.keys()
            if p in provs_map and (not providers_filter or p in providers_filter)
        ]

    logger.info(
        "[fusion] pill=%s sort=%s providers=%s q='%s' keywords=%s year=%s..%s venue=%s",
        pill_key, sort, [p for p, _ in schedule],
        (query or "")[:80], keywords, year_from, year_to, venue,
    )

    def _make_ctx(prov_name: str, hints: list[str], *, per_prov: int = per_provider) -> SearchContext:
        return SearchContext(
            query=query,
            keywords=keywords or [],
            sort=sort,
            per_provider=per_prov,
            page=page,
            year_from=year_from,
            year_to=year_to,
            open_access_only=open_access_only,
            fulltext_only=fulltext_only,
            hints=hints,
            venue=venue,
        )

    pooled: list[UniformPaper] = []

    if venue:
        # Venue mode: run S2 first (awaited) with a boosted cap so venue-biased
        # results land at the top of the pool before dedup. Then fan out the
        # remaining providers in parallel as usual.
        s2_hints = _hints_for(provs_map.get("s2", []))
        s2_results = await _run_one("s2", _make_ctx("s2", s2_hints, per_prov=min(per_provider * 2, 50)))
        pooled.extend(s2_results)
        logger.info("[fusion] venue=%r — S2 first: %d papers", venue, len(s2_results))

        rest_tasks = [
            _run_one(prov_name, _make_ctx(prov_name, hints))
            for prov_name, hints in schedule
            if prov_name != "s2"
        ]
        rest_results = await asyncio.gather(*rest_tasks, return_exceptions=False)
        for rs in rest_results:
            pooled.extend(rs)
    else:
        tasks = [_run_one(prov_name, _make_ctx(prov_name, hints)) for prov_name, hints in schedule]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        for rs in results:
            pooled.extend(rs)

    # Year filter (safety net — providers that don't support year natively
    # may still return out-of-range rows)
    if year_from is not None or year_to is not None:
        pooled = filter_by_year(pooled, year_from, year_to)

    deduped = dedupe_papers(pooled)
    logger.info("[fusion] %d raw → %d deduped (pill=%s)", len(pooled), len(deduped), pill_key)
    return deduped
