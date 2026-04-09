"""
search/pipeline.py
==================
Orchestrates the full search pipeline:

  brief → query_generator → [s2_client, arxiv_client] → dedup
        → hard_filter → reranker → SearchResult

This is the only module that imports the others. Everything else is standalone.
Swap components by passing custom callables via the factory arguments.
"""

from __future__ import annotations

import datetime
import logging
import time
from typing import Callable, Dict, List, Optional

from .config import SearchConfig, load_config
from .models import Paper, ResearchBrief, SearchQuery, SearchResult
from . import query_generator as _qg
from . import s2_client as _s2
from . import arxiv_client as _arxiv
from . import reranker as _reranker

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Thin literature threshold
# ---------------------------------------------------------------------------
_MIN_CANDIDATES_FOR_RERANK = 2   # if fewer papers survive filters, emit thin-literature


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run(
    brief: ResearchBrief,
    config_path: Optional[str] = None,
    cfg: Optional[SearchConfig] = None,
) -> SearchResult:
    """
    Run the full search pipeline.

    Args:
        brief:       Research brief (10-pointer struct).
        config_path: Path to config.yaml (overrides default).
        cfg:         Pre-loaded SearchConfig (overrides config_path).

    Returns:
        SearchResult with ranked papers and metadata.
    """
    if cfg is None:
        cfg = load_config(config_path)

    logger.info("=== Search Pipeline Start ===")
    logger.info("Brief: %s", brief.system_description[:80])

    # -----------------------------------------------------------------------
    # Step 1: Generate MECE queries
    # -----------------------------------------------------------------------
    logger.info("[1/5] Generating search queries...")
    queries = _qg.generate_queries(brief, cfg)
    for q in queries:
        logger.info("  [%s] %s", q.query_type, q.text)

    # -----------------------------------------------------------------------
    # Step 2: Search sources
    # -----------------------------------------------------------------------
    logger.info("[2/5] Searching sources...")
    all_raw: List[Paper] = []

    if cfg.sources.semantic_scholar:
        for i, q in enumerate(queries):
            if i > 0:
                time.sleep(2.0)  # S2 rate limit: 1 TPS (2s for safety)
            logger.info("  S2 ← %r", q.text)
            try:
                results = _s2.search(
                    query=q.text,
                    api_key=cfg.semantic_scholar_key,
                    filters=cfg.filters,
                    limit=cfg.retrieval.results_per_query,
                )
                all_raw.extend(results)
                logger.info("    → %d results", len(results))
            except Exception as e:
                logger.warning("  S2 search failed for %r: %s", q.text, e)

    if cfg.sources.arxiv:
        for q in queries:
            logger.info("  arXiv ← %r", q.text)
            try:
                results = _arxiv.search(
                    query=q.text,
                    filters=cfg.filters,
                    limit=cfg.retrieval.results_per_query,
                )
                all_raw.extend(results)
                logger.info("    → %d results", len(results))
            except Exception as e:
                logger.warning("  arXiv search failed for %r: %s", q.text, e)

    logger.info("  Total raw candidates: %d", len(all_raw))

    # -----------------------------------------------------------------------
    # Step 3: Deduplicate
    # -----------------------------------------------------------------------
    logger.info("[3/5] Deduplicating...")
    unique_papers = _deduplicate(all_raw)
    logger.info("  After dedup: %d unique papers", len(unique_papers))

    # -----------------------------------------------------------------------
    # Step 4: Apply hard filters
    # -----------------------------------------------------------------------
    # Filters were already applied per-source but dedup may have merged
    # papers where only one instance had a arxiv_id (open access signal).
    # Re-check open_access after dedup merge.
    passed = [p for p in unique_papers if p.passed_filters]
    failed = [p for p in unique_papers if not p.passed_filters]
    logger.info("[4/5] After hard filters: %d passed, %d filtered", len(passed), len(failed))

    # -----------------------------------------------------------------------
    # Thin literature check
    # -----------------------------------------------------------------------
    thin = False
    thin_reason = ""
    if len(passed) < _MIN_CANDIDATES_FOR_RERANK:
        thin = True
        thin_reason = (
            f"Only {len(passed)} papers passed hard filters "
            f"(minimum {_MIN_CANDIDATES_FOR_RERANK}). "
            "This may indicate thin literature, poor query framing, "
            "or a highly novel space. Consider broadening the search or "
            "relaxing filters."
        )
        logger.warning("THIN LITERATURE: %s", thin_reason)

    # -----------------------------------------------------------------------
    # Step 5: Rerank
    # -----------------------------------------------------------------------
    ranked: List[Paper] = []
    if not thin and passed:
        logger.info("[5/5] Reranking %d candidates...", len(passed))
        ranked = _reranker.rerank(
            papers=passed,
            brief=brief,
            cfg=cfg,
            top_n=cfg.retrieval.top_n_after_rerank,
        )
        logger.info("  Top %d papers selected.", len(ranked))
    elif thin:
        # Return what we have, unranked
        ranked = passed
        logger.info("[5/5] Skipping rerank (thin literature).")

    logger.info("=== Search Pipeline Complete ===")

    return SearchResult(
        brief=brief,
        queries=queries,
        raw_candidates=all_raw,
        filtered_candidates=passed,
        ranked_papers=ranked,
        thin_literature=thin,
        thin_literature_reason=thin_reason,
        total_fetched=len(all_raw),
        total_after_filter=len(passed),
        total_after_dedup=len(unique_papers),
    )


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------

def _deduplicate(papers: List[Paper]) -> List[Paper]:
    """
    Remove duplicate papers. Dedup key: arxiv_id > DOI > normalised title.
    When a duplicate is found, prefer the richer record (more metadata).
    """
    seen: Dict[str, Paper] = {}

    for p in papers:
        key = p.dedup_key()
        if key not in seen:
            seen[key] = p
        else:
            # Prefer the record that has open_access=True or more metadata
            existing = seen[key]
            if _richness(p) > _richness(existing):
                # Merge: carry over citation count from the richer source
                if p.citation_count == 0 and existing.citation_count > 0:
                    p.citation_count = existing.citation_count
                seen[key] = p

    return list(seen.values())


def _richness(p: Paper) -> int:
    """Heuristic richness score for dedup preference."""
    score = 0
    if p.open_access:
        score += 4
    if p.arxiv_id:
        score += 3
    if p.pdf_url:
        score += 2
    if p.doi:
        score += 2
    if p.abstract:
        score += 1
    if p.citation_count > 0:
        score += 1
    return score
