"""
search/run.py
=============
CLI entry point for the full orchestrated pipeline.

Usage (inline brief):
    python -m search.run \\
        --system "BM25 retrieval stack for product search" \\
        --metric F1 --current 0.71 --target 0.80 \\
        --dataset "BEIR/NQ" \\
        --tried "BM25 + cross-encoder reranker" \\
        --prior-results "F1=0.73, stalled" \\
        --hardware "1x A100 80GB" --timeline 14 \\
        --failure "No improvement after 2 weeks" \\
        --method BM25 --library rank_bm25

Usage (brief from JSON file):
    python -m search.run --brief brief.json

Options:
    --no-analysis       Skip deep analysis (search + download only)
    --no-download       Skip PDF download (search + rerank only)
    --stage2-off        Disable LLM reranker (embedding-only rerank)
    --downloads-dir     Override downloads folder path
    --top-n             Override final reranked count
    --config            Override config.yaml path
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import load_config
from .models import ResearchBrief
from .orchestrator import Orchestrator


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _setup_logging(level: str = "INFO") -> None:
    # Force unbuffered output so logs appear immediately in terminal
    import os
    os.environ["PYTHONUNBUFFERED"] = "1"

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Remove any handlers that may have been added by imported libraries
    root.handlers.clear()

    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s [%(levelname)-5s] %(message)s",
        datefmt="%H:%M:%S",
    ))
    root.addHandler(handler)


# ---------------------------------------------------------------------------
# Brief construction
# ---------------------------------------------------------------------------

def _brief_from_file(path: str) -> ResearchBrief:
    """Load a ResearchBrief from a JSON file."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return ResearchBrief(
        system_description=data["system_description"],
        primary_metric=data["primary_metric"],
        current_value=float(data["current_value"]),
        target_value=float(data["target_value"]),
        dataset=data["dataset"],
        tried_so_far=data.get("tried_so_far", ""),
        prior_results=data.get("prior_results", ""),
        hardware=data.get("hardware", ""),
        timeline_days=int(data.get("timeline_days", 14)),
        failure_condition=data.get("failure_condition", ""),
        current_method=data.get("current_method", ""),
        current_library=data.get("current_library", ""),
    )


def _brief_from_args(args: argparse.Namespace) -> ResearchBrief:
    """Construct a ResearchBrief from CLI arguments."""
    return ResearchBrief(
        system_description=args.system,
        primary_metric=args.metric,
        current_value=float(args.current),
        target_value=float(args.target),
        dataset=args.dataset,
        tried_so_far=args.tried or "",
        prior_results=args.prior_results or "",
        hardware=args.hardware or "",
        timeline_days=int(args.timeline or 14),
        failure_condition=args.failure or "",
        current_method=args.method or "",
        current_library=args.library or "",
    )


# ---------------------------------------------------------------------------
# CLI parser
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="search.run",
        description="ResXiv — Full paper discovery pipeline: "
                    "search → rerank → select → download → analyse",
    )

    # Brief from file
    p.add_argument("--brief", help="Path to brief JSON file.")

    # Brief inline
    p.add_argument("--system", help="System description.")
    p.add_argument("--metric", help="Primary metric name.")
    p.add_argument("--current", type=float, help="Current metric value.")
    p.add_argument("--target", type=float, help="Target metric value.")
    p.add_argument("--dataset", help="Dataset / benchmark.")
    p.add_argument("--tried", help="What has been tried.")
    p.add_argument("--prior-results", help="Prior results summary.")
    p.add_argument("--hardware", help="Available hardware.")
    p.add_argument("--timeline", type=int, help="Timeline in days.")
    p.add_argument("--failure", help="Failure condition.")
    p.add_argument("--method", help="Current method.")
    p.add_argument("--library", help="Current library.")

    # Pipeline controls
    p.add_argument("--no-analysis", action="store_true",
                   help="Skip deep analysis.")
    p.add_argument("--no-download", action="store_true",
                   help="Skip PDF downloads.")
    p.add_argument("--no-recommend", action="store_true",
                   help="Skip recommendation engine.")
    p.add_argument("--stage2-off", action="store_true",
                   help="Disable LLM reranker (embedding-only).")
    p.add_argument("--downloads-dir",
                   help="Override downloads folder path.")
    p.add_argument("--top-n", type=int,
                   help="Override final reranked paper count.")
    p.add_argument("--config",
                   help="Override config.yaml path.")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    return p


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.log_level)

    # ── Build brief ──
    if args.brief:
        brief = _brief_from_file(args.brief)
    elif args.system and args.metric and args.current is not None and args.target is not None and args.dataset:
        brief = _brief_from_args(args)
    else:
        parser.error(
            "Provide either --brief <file.json> or all of: "
            "--system --metric --current --target --dataset"
        )
        return 1  # unreachable but keeps type checker happy

    # ── Load config + apply overrides ──
    cfg = load_config(args.config)

    if args.no_analysis:
        cfg.analysis.enabled = False
    if args.no_download:
        cfg.downloads.download_pdf = False
    if args.no_recommend:
        cfg.recommendation.enabled = False
    if args.stage2_off:
        cfg.tiered_reranker.stage2_enabled = False
    if args.downloads_dir:
        cfg.downloads.base_dir = args.downloads_dir
    if args.top_n:
        cfg.retrieval.top_n_after_rerank = args.top_n

    # ── Run orchestrator ──
    orchestrator = Orchestrator(cfg=cfg)
    session = orchestrator.run(brief)

    # ── Print summary ──
    print()
    print("=" * 70)
    print(f"  SESSION: {session.session_id}")
    print(f"  STATUS:  {session.status}")
    print("=" * 70)

    if session.error:
        print(f"  ERROR: {session.error}")
        return 1

    print(f"  Candidates searched:  {len(session.all_candidates)}")
    print(f"  After reranking:      {len(session.reranked_papers)}")
    print(f"  Selected for review:  {len(session.selected_papers)}")
    print()

    for i, record in enumerate(session.paper_records, 1):
        status = "✓" if record.analysis_complete else ("⬇" if record.pdf_downloaded else "✗")
        score = f"{record.rerank_score:.1f}" if record.rerank_score else "N/A"
        print(f"  {status} [{score}] {record.title[:65]}")
        if record.analysis_summary:
            summary = record.analysis_summary
            rec = summary.get("recommendation", "")
            if rec:
                print(f"        Recommendation: {rec}")

    print()
    print(f"  Downloads folder: {orchestrator.download_manager.base_dir}")
    print("=" * 70)

    return 0


if __name__ == "__main__":
    sys.exit(main())
