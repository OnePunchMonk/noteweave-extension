"""
search/orchestrator.py
=======================
End-to-end pipeline orchestrator.

Wires together every stage of the paper discovery pipeline:

    ┌────────────┐     ┌───────────┐     ┌──────────────┐
    │  Brief     │────▶│  Query    │────▶│  S2 + arXiv  │
    │  (root Q)  │     │  Generator│     │  Search      │
    └────────────┘     └───────────┘     └──────┬───────┘
                                                │
                                     ┌──────────▼───────────┐
                                     │  Dedup + Hard Filter  │
                                     └──────────┬───────────┘
                                                │
                              ┌─────────────────▼─────────────────┐
                              │  Tiered Reranker                  │
                              │  Stage 1: MiniLM (vs root query)  │
                              │  Stage 2: LLM    (vs root query)  │
                              └─────────────────┬─────────────────┘
                                                │
                                     ┌──────────▼───────────┐
                                     │  Paper Selector      │
                                     │  LLM picks 1–7       │
                                     └──────────┬───────────┘
                                                │
                              ┌─────────────────▼─────────────────┐
                              │  Download Manager                  │
                              │  Cache-aware PDF download          │
                              └─────────────────┬─────────────────┘
                                                │
                              ┌─────────────────▼─────────────────┐
                              │  Analysis Runner                   │
                              │  docling → deep_analysis → txt    │
                              └─────────────────┬─────────────────┘
                                                │
                              ┌─────────────────▼─────────────────┐
                              │  Recommender                       │
                              │  Phase 1: Rank by trustworthiness  │
                              │  Phase 2: Action plan (Haiku)      │
                              └─────────────────┬─────────────────┘
                                                │
                              ┌─────────────────▼─────────────────┐
                              │  Session Manifest (UUID.json)      │
                              │  + Recommendation (UUID.md)        │
                              └───────────────────────────────────┘

Each component is independently swappable via config.  The orchestrator
holds no state between runs — all persistent state lives in ``downloads/``.

SOLID principles:
  - S: Each module has a single responsibility.
  - O: New rerankers/selectors/downloaders plug in without modifying orchestrator.
  - L: EmbeddingRerankerStage and LLMRerankerStage are interchangeable.
  - I: Modules depend on narrow interfaces (Paper, PaperRecord, ResearchBrief).
  - D: Orchestrator depends on abstractions (config), not concrete implementations.

DRY:
  - Paper dedup/filter logic stays in pipeline.py (reused, not duplicated).
  - Slug generation is a single static method on PaperRecord.
  - Config resolution is centralized in config.py.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from .analysis_runner import AnalysisRunner
from .config import SearchConfig, load_config
from .download_manager import DownloadManager
from .models import (
    Paper,
    PaperRecord,
    QuerySession,
    ResearchBrief,
    SearchQuery,
)
from .paper_selector import select_papers
from .recommender import Recommender
from .tiered_reranker import tiered_rerank
from . import query_generator as _qg
from . import s2_client as _s2
from . import arxiv_client as _arxiv

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dedup + filter (reused from pipeline.py logic, kept DRY)
# ---------------------------------------------------------------------------

def _deduplicate(papers: List[Paper]) -> List[Paper]:
    """Remove duplicate papers by dedup_key. Prefer richer records."""
    seen: Dict[str, Paper] = {}
    for p in papers:
        key = p.dedup_key()
        if key not in seen:
            seen[key] = p
        else:
            existing = seen[key]
            if _richness(p) > _richness(existing):
                if p.citation_count == 0 and existing.citation_count > 0:
                    p.citation_count = existing.citation_count
                seen[key] = p
    return list(seen.values())


def _richness(p: Paper) -> int:
    score = 0
    if p.abstract:
        score += 2
    if p.arxiv_id:
        score += 2
    if p.doi:
        score += 1
    if p.citation_count > 0:
        score += 1
    if p.open_access:
        score += 1
    if p.authors:
        score += 1
    return score


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

class Orchestrator:
    """
    Stateless pipeline orchestrator.

    Each call to ``run()`` creates a new UUID-tracked QuerySession and
    executes the full pipeline.  Persistent state (downloads, analyses)
    is managed by the DownloadManager on disk.
    """

    def __init__(
        self,
        cfg: Optional[SearchConfig] = None,
        config_path: Optional[str] = None,
    ):
        self._cfg = cfg or load_config(config_path)
        self._dm = DownloadManager(self._cfg)
        self._runner = AnalysisRunner(self._cfg, self._dm)
        self._recommender = Recommender(self._cfg, self._dm)

    @property
    def download_manager(self) -> DownloadManager:
        return self._dm

    def run(self, brief: ResearchBrief) -> QuerySession:
        """
        Execute the full pipeline for a research brief.

        Args:
            brief: The 10-point research brief (root query).

        Returns:
            QuerySession with all results, including paper records.
        """
        session = QuerySession(brief=brief)
        logger.info("=" * 70)
        logger.info("SESSION %s", session.session_id)
        logger.info("=" * 70)
        logger.info("Root query: %s", brief.system_description[:80])

        try:
            # ── Step 1: Generate queries ──
            session.status = "searching"
            logger.info("[1/6] Generating MECE search queries...")
            session.queries = _qg.generate_queries(brief, self._cfg)
            for q in session.queries:
                logger.info("  [%s] %s", q.query_type, q.text)

            # ── Step 2: Search sources ──
            logger.info("[2/6] Searching S2 + arXiv...")
            raw = self._search_sources(session.queries)
            logger.info("  Raw candidates: %d", len(raw))

            # ── Step 3: Dedup + filter ──
            unique = _deduplicate(raw)
            passed = [p for p in unique if p.passed_filters]
            logger.info("  Dedup: %d → Filtered: %d", len(unique), len(passed))
            session.all_candidates = passed

            if len(passed) < 2:
                logger.warning("THIN LITERATURE: only %d papers survived filters.", len(passed))
                session.reranked_papers = passed
                session.selected_papers = passed
                session.status = "done"
                return session

            # ── Step 4: Two-stage reranking (against ROOT query) ──
            session.status = "reranking"
            logger.info("[3/6] Two-stage reranking (%d candidates)...", len(passed))
            session.reranked_papers = tiered_rerank(
                papers=passed,
                brief=brief,  # ROOT query — not search queries
                cfg=self._cfg,
            )
            logger.info("  Reranked: %d papers", len(session.reranked_papers))

            # ── Step 5: LLM paper selection (1–7) ──
            session.status = "selecting"
            logger.info("[4/6] LLM paper selection...")
            session.selected_papers = select_papers(
                papers=session.reranked_papers,
                brief=brief,
                cfg=self._cfg,
            )
            logger.info(
                "  Selected %d papers: %s",
                len(session.selected_papers),
                [p.title[:40] for p in session.selected_papers],
            )

            # ── Step 6: Download + deep analysis ──
            session.status = "downloading"
            logger.info("[5/7] Downloading papers (with fallback)...")
            records: List[PaperRecord] = []

            # Build a ranked fallback pool: reranked papers not already selected
            selected_keys = {p.dedup_key() for p in session.selected_papers}
            fallback_pool = [
                p for p in session.reranked_papers
                if p.dedup_key() not in selected_keys
            ]
            fallback_idx = 0

            for paper in session.selected_papers:
                record = self._dm.ensure_paper(paper, session_id=session.session_id)
                if record.pdf_downloaded:
                    records.append(record)
                    continue

                # PDF failed — try alternatives from the fallback pool
                logger.warning(
                    "  PDF failed for '%s' — trying alternatives...", paper.title[:55]
                )
                replaced = False
                while fallback_idx < len(fallback_pool):
                    alt = fallback_pool[fallback_idx]
                    fallback_idx += 1
                    if alt.dedup_key() in {r.slug for r in records}:
                        continue  # already included
                    logger.info(
                        "  Fallback [%d/%d]: %s",
                        fallback_idx, len(fallback_pool), alt.title[:55],
                    )
                    alt_record = self._dm.ensure_paper(alt, session_id=session.session_id)
                    if alt_record.pdf_downloaded:
                        records.append(alt_record)
                        replaced = True
                        logger.info("  Fallback succeeded: %s", alt.title[:55])
                        break
                    else:
                        logger.warning(
                            "  Fallback also failed (no PDF): %s", alt.title[:55]
                        )

                if not replaced:
                    # Keep the failed record in the list so the manifest is complete
                    records.append(record)
                    logger.warning(
                        "  No working fallback found for: %s", paper.title[:55]
                    )

            session.status = "analysing"
            logger.info("[6/7] Running deep analysis...")
            for record in records:
                if record.analysis_complete and self._cfg.downloads.skip_if_cached:
                    logger.info("  ✓ Analysis cached: %s", record.slug)
                else:
                    logger.info("  → Analysing: %s", record.slug)
                    self._runner.analyze_paper(record)

            session.paper_records = records

            # ── Step 7: Recommendation engine ──
            session.status = "recommending"
            logger.info("[7/7] Generating research action plan...")
            rec_path = self._recommender.recommend(
                brief=brief,
                records=records,
                session_id=session.session_id,
            )

            session.status = "done"

            # ── Save session manifest ──
            self._save_manifest(session, rec_path)
            logger.info("=" * 70)
            logger.info("SESSION COMPLETE: %s", session.session_id)
            logger.info("  Papers: %d selected, %d downloaded, %d analysed",
                        len(session.selected_papers),
                        sum(1 for r in records if r.pdf_downloaded),
                        sum(1 for r in records if r.analysis_complete))
            for r in records:
                pdf_ok = "[pdf OK]" if r.pdf_downloaded else "[NO PDF]"
                ana_ok = "[analysed]" if r.analysis_complete else "[no analysis]"
                logger.info("  %s %s %s", pdf_ok, ana_ok, r.title[:55])
            if rec_path:
                logger.info("  Action plan: %s", rec_path)
            logger.info("=" * 70)

        except Exception as e:
            session.status = "failed"
            session.error = str(e)
            logger.error("Session failed: %s", e, exc_info=True)

        return session

    # ------------------------------------------------------------------
    # Internal: search sources
    # ------------------------------------------------------------------

    def _search_sources(self, queries: List[SearchQuery]) -> List[Paper]:
        """Search all enabled sources for all queries."""
        all_raw: List[Paper] = []

        if self._cfg.sources.semantic_scholar:
            for i, q in enumerate(queries):
                if i > 0:
                    time.sleep(2.0)  # S2 rate limit: 1 TPS (2s for safety)
                try:
                    results = _s2.search(
                        query=q.text,
                        api_key=self._cfg.semantic_scholar_key,
                        filters=self._cfg.filters,
                        limit=self._cfg.retrieval.results_per_query,
                    )
                    all_raw.extend(results)
                    logger.info("  S2 [%s]: %d results", q.query_type, len(results))
                except Exception as e:
                    logger.warning("  S2 failed for %r: %s", q.text, e)

        if self._cfg.sources.arxiv:
            for i, q in enumerate(queries):
                if i > 0:
                    time.sleep(3.0)  # arXiv ToS: 3s between requests
                try:
                    results = _arxiv.search(
                        query=q.text,
                        filters=self._cfg.filters,
                        limit=self._cfg.retrieval.results_per_query,
                    )
                    all_raw.extend(results)
                    logger.info("  arXiv [%s]: %d results", q.query_type, len(results))
                except Exception as e:
                    logger.warning("  arXiv failed for %r: %s", q.text, e)

        return all_raw

    # ------------------------------------------------------------------
    # Internal: save session manifest
    # ------------------------------------------------------------------

    def _save_manifest(
        self,
        session: QuerySession,
        recommendation_path: Optional[Path] = None,
    ) -> None:
        """
        Save a comprehensive session manifest JSON.

        This manifest tracks:
          - Session UUID and status
          - The root query (brief)
          - Generated search queries
          - Pipeline statistics (fetched → dedup → filtered → reranked → selected)
          - For each paper: download state, analysis state, scores, slug
          - Path to the generated recommendation markdown

        Saved to: search_results/session_<uuid>.json
        """
        results_dir = Path(self._cfg.output.results_dir).resolve()
        results_dir.mkdir(parents=True, exist_ok=True)
        out_path = results_dir / f"session_{session.session_id}.json"

        manifest: Dict[str, Any] = {
            "session_id": session.session_id,
            "status": session.status,
            "brief": {
                "system_description": session.brief.system_description if session.brief else "",
                "primary_metric": session.brief.primary_metric if session.brief else "",
                "current_value": session.brief.current_value if session.brief else 0,
                "target_value": session.brief.target_value if session.brief else 0,
                "dataset": session.brief.dataset if session.brief else "",
                "root_query_text": session.brief.to_text_block() if session.brief else "",
            },
            "queries": [
                {
                    "type": q.query_type,
                    "text": q.text,
                    "rationale": q.rationale,
                }
                for q in session.queries
            ],
            "pipeline_stats": {
                "total_candidates": len(session.all_candidates),
                "after_reranking": len(session.reranked_papers),
                "selected_for_review": len(session.selected_papers),
                "papers_downloaded": sum(
                    1 for r in session.paper_records if r.pdf_downloaded
                ),
                "papers_analysed": sum(
                    1 for r in session.paper_records if r.analysis_complete
                ),
            },
            "papers": [
                {
                    "title": r.title,
                    "slug": r.slug,
                    "arxiv_id": r.arxiv_id,
                    "doi": r.doi,
                    "url": r.url,
                    "year": r.year,
                    "citation_count": r.citation_count,
                    "rerank_score": r.rerank_score,
                    "rerank_rationale": r.rerank_rationale,
                    "pdf_downloaded": r.pdf_downloaded,
                    "pdf_path": r.pdf_path,
                    "analysis_complete": r.analysis_complete,
                    "analysis_path": r.analysis_path,
                    "analysis_summary": r.analysis_summary,
                    "download_folder": str(
                        self._dm.base_dir / r.slug
                    ),
                    "session_ids": r.session_ids,
                }
                for r in session.paper_records
            ],
            "recommendation": {
                "generated": recommendation_path is not None,
                "path": str(recommendation_path) if recommendation_path else None,
            },
        }

        if session.error:
            manifest["error"] = session.error

        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)
        logger.info("Session manifest: %s", out_path)
