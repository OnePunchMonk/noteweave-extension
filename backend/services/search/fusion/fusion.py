"""
services/search/fusion/fusion.py — Top-level search router.

Routing rules:

  1. Default (no explicit `providers`, no `venue`):
       gemini grounded + native arxiv (local ES+Qdrant RRF)
       → race-with-grace: native lands first (~3s), gemini gets 10s grace
       → if both return: RRF-merge; if gemini empty/timeout: ship native alone
       → returns at native latency during gemini outages

  2. `venue="<name>"` set:
       Filter local ES by venue field first (arxiv_papers.venue is populated
       by the s2_enrich cron). If 0 hits, fall back to a live S2 call which
       has venue support natively. Gemini is NOT included for venue queries —
       it has no venue filter and would dilute precision.

  3. `providers="arxiv,s2,openalex"` (or any explicit list):
       Honor the user's intent literally — call ONLY those providers.
       Skip gemini and native. Useful for "give me ONLY OpenAlex results"
       or A/B comparisons.

The 12-provider fan-out is still implemented (`_call_explicit_providers`)
but only triggers when the caller asks for it via `providers=`.

Eval data that justified this design (eval_fusion_vs_native/):
  - gemini @ 0.408 mean nDCG@10 (0.638 when it succeeds, 36% empty)
  - native @ 0.333 mean nDCG@10 (always returns, never empty)
  - 12-provider fusion @ 0.132 mean nDCG@10 (44% returned 0 relevant)
"""
from __future__ import annotations

import asyncio
import logging
import os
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
from services.search.fusion import gemini_search as _gemini
from services.search.fusion import native_arxiv as _native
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

# Order matters: dedupe ties go to first-seen, so providers with
# enriched metadata (citations, venue) should fire BEFORE preprint-only
# providers. Concretely: when arXiv and OpenAlex both have the same paper,
# we want OpenAlex's record (which has citation_count + venue) to be the
# canonical copy. The merger in dedupe.py preserves fields either way, but
# putting enriched providers first also makes ties tiebreak the right way.
_PROVIDER_MODULES = {
    "s2":             _s2,           # citations + venue
    "openalex":       _openalex,     # citations + venue
    "pubmed":         _pubmed,       # venue (journal_ref)
    "europepmc":      _epmc,         # venue
    "arxiv":          _arxiv,        # local ES — broad recall, no cites
    "biorxiv":        _biorxiv,
    "medrxiv":        _medrxiv,
    "chemrxiv":       _chemrxiv,
    "huggingface":    _hf,
    "clinicaltrials": _ct,
    "isrctn":         _isrctn,
    "pubchem":        _pubchem,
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


async def _fusion_search_legacy(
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
    """LEGACY 12-provider fan-out. Kept reachable via NW_FUSION_MODE=legacy
    for comparison testing. Default callers should use fusion_search() which
    dispatches to the hybrid (gemini + native) path.

    Fan out across providers selected by `pill`, return deduped papers.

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


# ──────────────────────────────────────────────────────────────────────────────
# Hybrid search: gemini grounded → native fallback → RRF merge
# ──────────────────────────────────────────────────────────────────────────────

# RRF constant. 60 is the standard from Cormack et al. 2009 — also what
# native_search uses internally to fuse ES + Qdrant. Keep them aligned.
_RRF_K = 60

# How many gemini hits we need before we skip native. If gemini returns at
# least this many, we still call native in parallel (it's nearly free) and
# use it for RRF; if gemini returns less, native carries the result list.
_GEMINI_SUFFICIENT_THRESHOLD = 5


def _log_late_gemini(task: asyncio.Task) -> None:
    """Done-callback for a gemini search that didn't make it inside the
    grace window. We just observe the outcome — the result is discarded
    because the caller already returned."""
    try:
        late = task.result()
        logger.info("[fusion-hybrid] late gemini eventually returned %d papers (discarded)", len(late))
    except Exception as e:
        logger.info("[fusion-hybrid] late gemini eventually failed: %s", e)


def _rrf_key(p: UniformPaper) -> str:
    """Stable cross-retriever paper id. Matches dedupe.py's strategy so
    'same paper from different retrievers' collapses to one bucket."""
    doi = (p.get("doi") or "").strip().lower()
    if doi:
        return f"doi:{doi}"
    aid = (p.get("arxiv_id") or "").strip().lower()
    if aid:
        return f"arxiv:{aid}"
    title = (p.get("title") or "").strip().lower()
    return f"t:{title[:80]}"


def _merge_paper(existing: UniformPaper, new: UniformPaper) -> UniformPaper:
    """Field-level merge: prefer non-empty values, max citations, longer
    abstract, longest author list. Source string accumulates contributors."""
    merged = dict(existing)
    for field in ("doi", "arxiv_id", "venue", "url", "pdf_url",
                  "publication_year", "published"):
        if not merged.get(field) and new.get(field):
            merged[field] = new[field]
    if (new.get("citation_count") or 0) > (merged.get("citation_count") or 0):
        merged["citation_count"] = new["citation_count"]
    if len(new.get("abstract") or "") > len(merged.get("abstract") or ""):
        merged["abstract"] = new["abstract"]
    if len(new.get("authors") or []) > len(merged.get("authors") or []):
        merged["authors"] = new["authors"]
    src_e = merged.get("source") or ""
    src_n = new.get("source") or ""
    if src_e and src_n and src_e != src_n:
        parts = sorted({s for s in src_e.split("+") + src_n.split("+") if s})
        merged["source"] = "+".join(parts)
    elif src_n and not src_e:
        merged["source"] = src_n
    return merged


def _rrf_merge(*ranked_lists: list[UniformPaper]) -> list[UniformPaper]:
    """N-way Reciprocal Rank Fusion.

    Score per paper = Σ 1/(k+rank_in_list_i), where a paper missing from
    a list contributes 0 from that list. Same paper across lists has its
    metadata merged. Returns papers sorted by RRF score descending.
    """
    rrf: dict[str, float] = {}
    paper_by_key: dict[str, UniformPaper] = {}

    for ranked in ranked_lists:
        if not ranked:
            continue
        for rank, p in enumerate(ranked, start=1):
            k = _rrf_key(p)
            rrf[k] = rrf.get(k, 0.0) + 1.0 / (_RRF_K + rank)
            if k not in paper_by_key:
                paper_by_key[k] = dict(p)
            else:
                paper_by_key[k] = _merge_paper(paper_by_key[k], p)

    ordered_keys = sorted(rrf.keys(), key=lambda k: -rrf[k])
    return [paper_by_key[k] for k in ordered_keys]


# How long to wait for gemini AFTER native has returned. Gemini's typical
# success latency is 30-50s; native returns in 200ms-3s. If we waited for
# gemini's full timeout on every query, every user pays the long-pole
# latency. Instead: once native is back, give gemini at most this long
# to also complete. If it does, RRF-merge; if not, ship native alone and
# log gemini's eventual outcome whenever it lands (in the background).
_GEMINI_GRACE_AFTER_NATIVE_S = float(os.environ.get("NW_GEMINI_GRACE_S", "10.0"))


async def _fusion_search_hybrid(
    *,
    query: str,
    per_provider: int,
    year_from: Optional[int],
    year_to: Optional[int],
) -> list[UniformPaper]:
    """Default search path. Runs gemini and native concurrently. As soon
    as native returns, gives gemini a short grace window to also complete,
    then RRF-merges if both succeeded — or returns native alone if gemini
    is still hanging or has already failed.

    During gemini outages (503s, model overload), this means most queries
    return at native's latency (~3s) instead of gemini's timeout (~30s).
    """
    if not query.strip():
        return []

    t0 = time.monotonic()
    gem_task = asyncio.create_task(_gemini.search(query, top_k=per_provider))
    nat_task = asyncio.create_task(_native.search(query, top_k=per_provider))

    # Wait for native first — it's the always-available fallback.
    try:
        nat_results = await nat_task
    except Exception as e:
        logger.warning("[fusion-hybrid] native failed: %s", e)
        nat_results = []

    # Now race gemini against a grace window. Whichever resolves first wins.
    if gem_task.done():
        # Gemini already finished (success or fast fail) — collect its result.
        try:
            gem_results = gem_task.result()
        except Exception as e:
            logger.warning("[fusion-hybrid] gemini failed: %s", e)
            gem_results = []
    else:
        try:
            gem_results = await asyncio.wait_for(
                asyncio.shield(gem_task), timeout=_GEMINI_GRACE_AFTER_NATIVE_S,
            )
        except asyncio.TimeoutError:
            # Native already has results — ship them. Detach gemini so it
            # finishes in the background; whatever it returns gets logged
            # by gemini_search.search() but doesn't block this query.
            logger.info(
                "[fusion-hybrid] gemini still pending after %.1fs grace — returning native only",
                _GEMINI_GRACE_AFTER_NATIVE_S,
            )
            gem_task.add_done_callback(_log_late_gemini)
            gem_results = []
        except Exception as e:
            logger.warning("[fusion-hybrid] gemini failed: %s", e)
            gem_results = []

    n_gem = len(gem_results)
    n_nat = len(nat_results)

    # Decide the merge strategy based on what we got back.
    if n_gem == 0 and n_nat == 0:
        merged: list[UniformPaper] = []
    elif n_gem == 0:
        # Gemini failed — native carries the result.
        merged = nat_results
    elif n_nat == 0:
        # Native failed (ES/Qdrant down?) — gemini carries the result.
        merged = gem_results
    elif n_gem < _GEMINI_SUFFICIENT_THRESHOLD:
        # Gemini gave us so few that RRF would weight native too weakly.
        # Use native as the primary, gemini for tiebreak/enrichment.
        merged = _rrf_merge(nat_results, gem_results)
    else:
        # Both returned useful sets — RRF merge with gemini primary
        # (matches the eval finding: gemini-when-it-works > native).
        merged = _rrf_merge(gem_results, nat_results)

    # Year filter — providers don't always honour the bound natively.
    if year_from is not None or year_to is not None:
        merged = filter_by_year(merged, year_from, year_to)

    # Final dedupe (in case gemini and native returned the same paper with
    # slightly different titles that didn't match by DOI/arxiv_id alone).
    final = dedupe_papers(merged)

    dt_ms = int((time.monotonic() - t0) * 1000)
    logger.info(
        "[fusion-hybrid] gemini=%d native=%d → %d merged in %dms (q='%s')",
        n_gem, n_nat, len(final), dt_ms, (query or "")[:80],
    )
    return final[: max(per_provider, 1) * 2]  # keep some headroom for downstream rerank


async def _call_explicit_providers(
    *,
    providers: list[str],
    query: str,
    keywords: Optional[list[str]],
    sort: str,
    per_provider: int,
    page: int,
    year_from: Optional[int],
    year_to: Optional[int],
    open_access_only: bool,
    fulltext_only: bool,
    venue: Optional[str],
    pill: str,
) -> list[UniformPaper]:
    """Run an explicit subset of legacy providers (s2, openalex, pubmed, ...).

    This is the path when the caller passes `providers="s2,openalex"` —
    they want exactly those sources. Pill is still consulted for category
    hints, but the provider selection is the explicit list, not the pill's
    default routing.
    """
    pill_obj = resolve_pill(pill) or {}
    pill_key = pill_obj.get("key", "general")
    provs_map = dict(providers_for(pill_key))

    schedule: list[tuple[str, list[str]]] = []
    for prov_name in providers:
        prov_name = prov_name.strip().lower()
        if prov_name not in _PROVIDER_MODULES:
            logger.warning("[fusion] unknown provider '%s' — skipping", prov_name)
            continue
        # Use pill's hints if pill maps the provider, otherwise no hints
        hints = _hints_for(provs_map.get(prov_name, []))
        schedule.append((prov_name, hints))

    if not schedule:
        return []

    def _make_ctx(prov_name: str, hints: list[str]) -> SearchContext:
        return SearchContext(
            query=query, keywords=keywords or [], sort=sort,
            per_provider=per_provider, page=page,
            year_from=year_from, year_to=year_to,
            open_access_only=open_access_only, fulltext_only=fulltext_only,
            hints=hints, venue=venue,
        )

    logger.info(
        "[fusion] explicit providers=%s q='%s'",
        [p for p, _ in schedule], (query or "")[:80],
    )
    tasks = [_run_one(p, _make_ctx(p, h)) for p, h in schedule]
    results = await asyncio.gather(*tasks, return_exceptions=False)
    pooled = [paper for batch in results for paper in batch]
    if year_from is not None or year_to is not None:
        pooled = filter_by_year(pooled, year_from, year_to)
    return dedupe_papers(pooled)


async def _venue_search(
    *,
    venue: str,
    query: str,
    per_provider: int,
    year_from: Optional[int],
    year_to: Optional[int],
) -> list[UniformPaper]:
    """Venue-filtered search.

    Strategy:
      1. Query local ES `arxiv_papers` index, filtering by venue field.
         The s2_enrich cron populates this field for papers it's seen.
         Venue input goes through `expand_venue()` so users can pass
         "NeurIPS" or "ICML" and we'll also try the long-form S2 uses
         ("Neural Information Processing Systems", etc).
      2. If we get 0 hits (venue not yet enriched), fall back to a live
         S2 call which has venue support natively.

    Gemini is intentionally skipped here — it doesn't expose a venue
    filter and would dilute precision.
    """
    # Use the existing native_arxiv module's underlying ES client to do a
    # venue-filtered query. We construct the ES body directly here because
    # native_search.search() doesn't expose venue filters.
    from services.search.fusion.providers.arxiv import _get_client, _ES_INDEX
    from services.search.fusion.venue_aliases import expand_venue

    es = _get_client()
    venue_filter = venue.strip()
    venue_phrases = expand_venue(venue_filter)

    pooled: list[UniformPaper] = []
    if es:
        must: list[dict] = []
        if query and query.strip():
            must.append({"multi_match": {
                "query": query, "fields": ["title^3", "abstract"],
                "type": "best_fields", "operator": "or",
            }})
        else:
            must.append({"match_all": {}})

        # Venue filter: try EVERY known phrase for this venue via OR. The
        # default ES `match` analyzer treats "NeurIPS" as one token and
        # never finds the 15k+ "Neural Information Processing Systems"
        # papers in the index — match_phrase with the alias list does.
        venue_clause = {
            "bool": {
                "should": [
                    {"match_phrase": {"venue": p}} for p in venue_phrases
                ],
                "minimum_should_match": 1,
            }
        }

        body: dict = {
            "query": {"bool": {
                "must": must,
                "filter": [venue_clause],
            }},
            "size": min(per_provider, 50),
            "_source": [
                "arxiv_id", "title", "abstract", "authors",
                "categories", "doi", "venue", "citation_count", "updated",
            ],
        }
        try:
            resp = es.search(index=_ES_INDEX, body=body)
            from services.search.fusion.providers.arxiv import _to_uniform as _arxiv_to_uniform
            hits = (resp.get("hits") or {}).get("hits") or []
            pooled = [_arxiv_to_uniform(h) for h in hits]
            # Splice venue + citation_count from the ES doc since the arxiv
            # provider's _to_uniform doesn't read them yet.
            for h, p in zip(hits, pooled):
                src = h.get("_source") or {}
                if src.get("venue") and not p.get("venue"):
                    p["venue"] = src["venue"]
                cc = src.get("citation_count")
                if cc and not p.get("citation_count"):
                    p["citation_count"] = cc
        except Exception as e:
            logger.warning("[fusion-venue] ES venue query failed: %s", e)

    if pooled:
        logger.info("[fusion-venue] %d hits from local ES (venue=%r)", len(pooled), venue_filter)
        if year_from is not None or year_to is not None:
            pooled = filter_by_year(pooled, year_from, year_to)
        return dedupe_papers(pooled)

    # Cache miss — fall back to live S2.
    logger.info("[fusion-venue] no local hits — calling live S2 for venue=%r", venue_filter)
    ctx = SearchContext(
        query=query, keywords=[], sort="relevance",
        per_provider=per_provider, page=1,
        year_from=year_from, year_to=year_to,
        open_access_only=False, fulltext_only=False,
        hints=[], venue=venue_filter,
    )
    s2_results = await _run_one("s2", ctx)
    if year_from is not None or year_to is not None:
        s2_results = filter_by_year(s2_results, year_from, year_to)
    return dedupe_papers(s2_results)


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
    """Top-level search router. Three branches:

    1. `providers_filter` set → call exactly those providers, nothing else.
       (Honors user intent, e.g. "s2,openalex" gives s2+openalex only.)
    2. `venue` set → ES venue-filter cache, fall back to live S2.
    3. Default → gemini grounded + native arxiv hybrid (RRF merge).

    Same signature as the old fusion_search so all callers
    (search_papers tool, /research API, exploration agent) work unchanged.
    """
    # Concatenate keywords into the query string — every retriever we call
    # from here treats them as additional search tokens.
    q = query.strip()
    if keywords:
        kw = " ".join(k for k in keywords if k and k.strip())
        if kw:
            q = (q + " " + kw).strip() if q else kw

    if not q:
        return []

    # ── Branch 1: explicit providers ──
    if providers_filter:
        return await _call_explicit_providers(
            providers=providers_filter, query=q, keywords=keywords,
            sort=sort, per_provider=per_provider, page=page,
            year_from=year_from, year_to=year_to,
            open_access_only=open_access_only, fulltext_only=fulltext_only,
            venue=venue, pill=pill,
        )

    # ── Branch 2: venue-targeted ──
    if venue and venue.strip():
        return await _venue_search(
            venue=venue, query=q, per_provider=per_provider,
            year_from=year_from, year_to=year_to,
        )

    # ── Branch 3: default hybrid (gemini + native, race-with-grace) ──
    return await _fusion_search_hybrid(
        query=q,
        per_provider=per_provider,
        year_from=year_from,
        year_to=year_to,
    )
