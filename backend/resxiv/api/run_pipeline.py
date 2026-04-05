#!/usr/bin/env python3
"""
api/run_pipeline.py
===================
Standalone pipeline executor — spawned as a subprocess by the API.

This script runs OUTSIDE the uvicorn process so:
    - It survives if uvicorn or Streamlit restarts
    - It doesn't block the API event loop
    - It updates RunStorage at each stage (the API reads it)

Usage (called by api/routes.py — not run manually):
    python -m api.run_pipeline <run_id> [--config path/to/config.yaml]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
from pathlib import Path

# Ensure project root is on sys.path
_PROJECT_ROOT = Path(__file__).parent.parent.resolve()
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pipeline_runner")


def run(run_id: str, config_path: str | None = None) -> None:
    """Execute the full pipeline for a given run_id."""
    from resxiv.core.config import load_config
    from resxiv.core.storage import RunStorage, Stage

    config = load_config(config_path)
    storage = RunStorage(base_dir=config.storage.runs_dir)

    logger.info("=" * 60)
    logger.info("Pipeline runner started for run %s", run_id)
    logger.info("=" * 60)

    storage.mark_run_status(run_id, "running")

    try:
        # Load brief
        brief_dict = storage.load_brief(run_id)

        # Build ResearchBrief
        from search.models import ResearchBrief

        brief = ResearchBrief(
            system_description=brief_dict["system_description"],
            primary_metric=brief_dict["primary_metric"],
            current_value=brief_dict["current_value"],
            target_value=brief_dict["target_value"],
            dataset=brief_dict["dataset"],
            tried_so_far=brief_dict.get("tried_so_far", ""),
            prior_results=brief_dict.get("prior_results", ""),
            hardware=brief_dict.get("hardware", ""),
            timeline_days=brief_dict.get("timeline_days", 14),
            failure_condition=brief_dict.get("failure_condition", ""),
            current_method=brief_dict.get("current_method", ""),
            current_library=brief_dict.get("current_library", ""),
            domain=brief_dict.get("domain", ""),
        )

        # Run the orchestrator
        from search.orchestrator import Orchestrator

        orchestrator = Orchestrator()

        # ── We intercept each stage to save to RunStorage progressively ──
        session = _run_with_stage_persistence(
            orchestrator, brief, run_id, storage, config,
        )

        # Final status
        final_status = "completed" if session.status == "done" else "failed"
        storage.update_manifest(
            run_id,
            status=final_status,
            paper_count=len(session.paper_records),
        )
        if session.error:
            storage.mark_run_status(run_id, "failed", error=session.error)

        logger.info("Pipeline %s for run %s", final_status, run_id)

    except Exception as e:
        tb = traceback.format_exc()
        logger.error("Pipeline crashed for run %s: %s\n%s", run_id, e, tb)
        storage.mark_run_status(
            run_id, "failed",
            error=f"{type(e).__name__}: {e}\n{tb[-500:]}",
        )


def _run_with_stage_persistence(orchestrator, brief, run_id, storage, config):
    """
    Run the orchestrator and persist artifacts to RunStorage after each stage.

    This duplicates the orchestrator's run() call, but hooks into the session
    object after each step completes to save intermediate results.
    """
    from dataclasses import asdict
    from pathlib import Path

    from resxiv.core.storage import Stage
    from resxiv.core.llm_provider import set_usage_context, clear_usage_context
    from search.models import QuerySession

    session = QuerySession(brief=brief)
    cfg = orchestrator._cfg
    dm = orchestrator._dm
    runner = orchestrator._runner
    recommender = orchestrator._recommender

    # Activate per-call token logging for this run
    _runs_dir = Path(cfg.storage.runs_dir).resolve()
    set_usage_context(session_id=session.session_id, runs_dir=_runs_dir)

    from search import query_generator as _qg
    from search.paper_selector import select_papers
    from search.tiered_reranker import tiered_rerank

    logger.info("SESSION %s", session.session_id)

    try:
        # ── Step 1: Generate queries ──
        session.status = "searching"
        storage.update_manifest(run_id, current_stage=Stage.SEARCH, status="running")

        logger.info("[1/7] Generating MECE search queries...")
        session.queries = _qg.generate_queries(brief, cfg)

        storage.save_stage_json(run_id, Stage.SEARCH, "queries.json", [
            {"type": q.query_type, "text": q.text, "rationale": q.rationale}
            for q in session.queries
        ])

        # ── Step 2: Search sources ──
        logger.info("[2/7] Searching S2 + arXiv...")
        raw = orchestrator._search_sources(session.queries)
        logger.info("  Raw candidates: %d", len(raw))

        # ── Step 3: Dedup + filter ──
        from search.orchestrator import _deduplicate
        unique = _deduplicate(raw)
        passed = [p for p in unique if p.passed_filters]
        logger.info("  Dedup: %d → Filtered: %d", len(unique), len(passed))
        session.all_candidates = passed

        storage.save_stage_json(run_id, Stage.SEARCH, "candidates.json", [
            {
                "title": p.title,
                "paper_id": p.paper_id,
                "source": p.source,
                "arxiv_id": p.arxiv_id,
                "year": p.year,
                "citation_count": p.citation_count,
                "abstract": (p.abstract[:300] if p.abstract else ""),
                "authors": getattr(p, 'authors', []),
            }
            for p in session.all_candidates
        ])
        storage.mark_stage_complete(run_id, Stage.SEARCH)

        if len(passed) < 2:
            logger.warning("THIN LITERATURE: only %d papers.", len(passed))
            session.reranked_papers = passed
            session.selected_papers = passed
            session.status = "done"
            storage.mark_stage_complete(run_id, Stage.RERANK)
            storage.mark_stage_complete(run_id, Stage.SELECT)
            return session

        # ── Step 4: Reranking ──
        session.status = "reranking"
        storage.update_manifest(run_id, current_stage=Stage.RERANK)
        logger.info("[3/7] Two-stage reranking (%d candidates)...", len(passed))
        session.reranked_papers = tiered_rerank(papers=passed, brief=brief, cfg=cfg)

        storage.save_stage_json(run_id, Stage.RERANK, "ranked_papers.json", [
            {
                "title": p.title,
                "paper_id": p.paper_id,
                "rerank_score": p.rerank_score,
                "rerank_rationale": p.rerank_rationale,
                "arxiv_id": p.arxiv_id,
                "year": p.year,
                "citation_count": p.citation_count,
                "abstract": (p.abstract[:250] if p.abstract else ""),
            }
            for p in session.reranked_papers
        ])
        storage.mark_stage_complete(run_id, Stage.RERANK)

        # ── Step 5: LLM paper selection ──
        session.status = "selecting"
        storage.update_manifest(run_id, current_stage=Stage.SELECT)
        logger.info("[4/7] LLM paper selection...")
        session.selected_papers = select_papers(papers=session.reranked_papers, brief=brief, cfg=cfg)

        storage.save_stage_json(run_id, Stage.SELECT, "selected_papers.json", [
            {
                "title": p.title,
                "paper_id": p.paper_id,
                "rerank_score": p.rerank_score,
                "rerank_rationale": getattr(p, 'rerank_rationale', ''),
                "arxiv_id": p.arxiv_id,
                "year": p.year,
                "citation_count": p.citation_count,
                "abstract": p.abstract or "",
                "authors": getattr(p, 'authors', []),
                "url": getattr(p, 'url', ''),
            }
            for p in session.selected_papers
        ])
        storage.mark_stage_complete(run_id, Stage.SELECT)

        # ── Step 6: Download + deep analysis ──
        session.status = "downloading"
        storage.update_manifest(run_id, current_stage=Stage.DOWNLOAD)
        logger.info("[5/7] Downloading papers (with fallback)...")

        records = []
        selected_keys = {p.dedup_key() for p in session.selected_papers}
        fallback_pool = [
            p for p in session.reranked_papers
            if p.dedup_key() not in selected_keys
        ]
        fallback_idx = 0

        for paper in session.selected_papers:
            record = dm.ensure_paper(paper, session_id=session.session_id)
            if record.pdf_downloaded:
                records.append(record)
                continue

            logger.warning("PDF failed for '%s' — trying alternatives...", paper.title[:55])
            replaced = False
            while fallback_idx < len(fallback_pool):
                alt = fallback_pool[fallback_idx]
                fallback_idx += 1
                if alt.dedup_key() in {r.slug for r in records}:
                    continue
                alt_record = dm.ensure_paper(alt, session_id=session.session_id)
                if alt_record.pdf_downloaded:
                    records.append(alt_record)
                    replaced = True
                    break
            if not replaced:
                records.append(record)

        storage.save_stage_json(run_id, Stage.DOWNLOAD, "download_manifest.json", [
            {
                "title": r.title,
                "slug": r.slug,
                "pdf_downloaded": r.pdf_downloaded,
                "pdf_path": r.pdf_path,
                "arxiv_id": r.arxiv_id,
            }
            for r in records
        ])
        storage.mark_stage_complete(run_id, Stage.DOWNLOAD)

        # ── Step 6b: Deep analysis ──
        session.status = "analysing"
        storage.update_manifest(run_id, current_stage=Stage.ANALYSIS)
        logger.info("[6/7] Running deep analysis...")
        for record in records:
            if record.analysis_complete and cfg.downloads.skip_if_cached:
                logger.info("  ✓ Analysis cached: %s", record.slug)
            else:
                logger.info("  → Analysing: %s", record.slug)
                runner.analyze_paper(record)

        session.paper_records = records

        # Save analysis artifacts
        analysed = [r for r in records if r.analysis_complete]
        if analysed:
            analysis_summary = []
            for r in analysed:
                analysis_summary.append({
                    "title": r.title,
                    "slug": r.slug,
                    "analysis_path": r.analysis_path,
                    "analysis_summary": r.analysis_summary,
                })
                paper_dir = dm.base_dir / r.slug
                for md_name in ("analysis.md", "analysis.txt"):
                    md_path = paper_dir / md_name
                    if md_path.exists():
                        content = md_path.read_text(encoding="utf-8")
                        storage.save_stage_markdown(
                            run_id, Stage.ANALYSIS, f"{r.slug}.md", content,
                        )
                        break

            storage.save_stage_json(
                run_id, Stage.ANALYSIS, "analysis_summary.json", analysis_summary,
            )
        storage.mark_stage_complete(run_id, Stage.ANALYSIS)

        # ── Step 7: Recommendation ──
        session.status = "recommending"
        storage.update_manifest(run_id, current_stage=Stage.RECOMMEND)
        logger.info("[7/7] Generating research action plan...")
        rec_path = recommender.recommend(
            brief=brief, records=records, session_id=session.session_id,
        )

        # Copy recommendation files into RunStorage
        results_dir = Path(config.output.results_dir).resolve()
        for md_file in results_dir.glob(f"{session.session_id}*.md"):
            content = md_file.read_text(encoding="utf-8")
            storage.save_stage_markdown(
                run_id, Stage.RECOMMEND, md_file.name, content,
            )
        rec_dir = Path(config.recommendation.output_dir).resolve()
        if rec_dir.exists():
            for md_file in rec_dir.glob(f"{session.session_id}*.md"):
                content = md_file.read_text(encoding="utf-8")
                # Everything is now a single recommendation.md
                # (progress tracking is merged into the plan)
                storage.save_stage_markdown(
                    run_id, Stage.RECOMMEND, "recommendation.md", content,
                )
        storage.mark_stage_complete(run_id, Stage.RECOMMEND)

        session.status = "done"

    except Exception as e:
        session.status = "failed"
        session.error = str(e)
        logger.error("Session failed: %s", e, exc_info=True)

    return session


def main():
    parser = argparse.ArgumentParser(description="Run ResXiv pipeline for a given run_id")
    parser.add_argument("run_id", help="UUID of the run to execute")
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    args = parser.parse_args()
    run(args.run_id, args.config)


if __name__ == "__main__":
    main()
