"""
search/main.py
==============
CLI entry point for the search pipeline.

Usage examples:

  # Run from a JSON brief file
  python -m search.main --brief brief.json

  # Run with inline flags (all 10 required fields)
  python -m search.main \\
    --system "BM25 retrieval stack for product search" \\
    --metric F1 \\
    --current 0.71 \\
    --target 0.80 \\
    --dataset "BEIR/NQ" \\
    --tried "BM25 + cross-encoder reranker" \\
    --prior-results "Reached 0.73, stalled" \\
    --hardware "1x A100 80GB" \\
    --timeline 14 \\
    --failure "No improvement in 2 weeks" \\
    --method BM25 \\
    --library rank_bm25

  # Override config
  python -m search.main --brief brief.json --config custom_config.yaml

  # Change provider at runtime
  python -m search.main --brief brief.json --query-provider anthropic --rerank-provider anthropic

Output:
  - Prints ranked papers to stdout (formatted)
  - Writes full JSON to <results_dir>/<timestamp>_results.json
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from .config import load_config
from .models import ResearchBrief
from . import pipeline


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m search.main",
        description="ResXiv Literature Search — Stage 2",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # Input modes
    input_group = p.add_mutually_exclusive_group(required=True)
    input_group.add_argument(
        "--brief", metavar="FILE",
        help="Path to a JSON file containing the research brief.",
    )
    input_group.add_argument(
        "--system", metavar="TEXT",
        help="One-sentence system description (use with --metric etc.).",
    )

    # Inline brief fields (used when --system is given)
    p.add_argument("--metric", default="")
    p.add_argument("--current", type=float, default=0.0, metavar="VALUE")
    p.add_argument("--target", type=float, default=0.0, metavar="VALUE")
    p.add_argument("--dataset", default="")
    p.add_argument("--tried", default="", metavar="TEXT")
    p.add_argument("--prior-results", default="", metavar="TEXT")
    p.add_argument("--hardware", default="unspecified")
    p.add_argument("--timeline", type=int, default=14, metavar="DAYS")
    p.add_argument("--failure", default="", metavar="TEXT")
    p.add_argument("--method", default="", metavar="TEXT")
    p.add_argument("--library", default="", metavar="TEXT")
    p.add_argument("--domain", default="")

    # Config
    p.add_argument("--config", metavar="FILE", help="Path to config.yaml")
    p.add_argument(
        "--query-provider",
        choices=["openai", "anthropic", "gemini"],
        help="Override query generator provider.",
    )
    p.add_argument(
        "--rerank-provider",
        choices=["openai", "anthropic", "gemini"],
        help="Override reranker provider.",
    )
    p.add_argument(
        "--top-n", type=int, default=None,
        help="Number of top papers to return (overrides config).",
    )
    p.add_argument(
        "--no-arxiv", action="store_true",
        help="Disable arXiv search (use S2 only).",
    )
    p.add_argument(
        "--no-s2", action="store_true",
        help="Disable Semantic Scholar search (use arXiv only).",
    )
    p.add_argument(
        "--output", metavar="FILE",
        help="Write JSON results to this file (default: auto-generated in results_dir).",
    )
    p.add_argument(
        "--quiet", action="store_true",
        help="Suppress progress logging.",
    )

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.quiet:
        logging.getLogger().setLevel(logging.WARNING)

    # -----------------------------------------------------------------------
    # Load config, apply CLI overrides
    # -----------------------------------------------------------------------
    cfg = load_config(args.config)

    if args.query_provider:
        cfg.query_generator.provider = args.query_provider
    if args.rerank_provider:
        cfg.reranker.provider = args.rerank_provider
    if args.top_n:
        cfg.retrieval.top_n_after_rerank = args.top_n
    if args.no_arxiv:
        cfg.sources.arxiv = False
    if args.no_s2:
        cfg.sources.semantic_scholar = False

    # -----------------------------------------------------------------------
    # Build brief
    # -----------------------------------------------------------------------
    if args.brief:
        brief = _brief_from_file(args.brief)
    else:
        brief = ResearchBrief(
            system_description=args.system,
            primary_metric=args.metric,
            current_value=args.current,
            target_value=args.target,
            dataset=args.dataset,
            tried_so_far=args.tried,
            prior_results=args.prior_results,
            hardware=args.hardware,
            timeline_days=args.timeline,
            failure_condition=args.failure,
            current_method=args.method,
            current_library=args.library,
            domain=args.domain,
        )

    # -----------------------------------------------------------------------
    # Run pipeline
    # -----------------------------------------------------------------------
    result = pipeline.run(brief=brief, cfg=cfg)

    # -----------------------------------------------------------------------
    # Output
    # -----------------------------------------------------------------------
    _print_results(result)
    _save_results(result, args.output, cfg)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _brief_from_file(path: str) -> ResearchBrief:
    """Load ResearchBrief from a JSON file."""
    with open(path) as f:
        data = json.load(f)
    return ResearchBrief(
        system_description=data.get("system_description", ""),
        primary_metric=data.get("primary_metric", ""),
        current_value=float(data.get("current_value", 0)),
        target_value=float(data.get("target_value", 0)),
        dataset=data.get("dataset", ""),
        tried_so_far=data.get("tried_so_far", ""),
        prior_results=data.get("prior_results", ""),
        hardware=data.get("hardware", ""),
        timeline_days=int(data.get("timeline_days", 14)),
        failure_condition=data.get("failure_condition", ""),
        current_method=data.get("current_method", ""),
        current_library=data.get("current_library", ""),
        domain=data.get("domain", ""),
        falsifiable_question=data.get("falsifiable_question", ""),
    )


def _print_results(result) -> None:
    """Print a human-readable summary to stdout."""
    print("\n" + "=" * 70)
    print("  SEARCH RESULTS")
    print("=" * 70)
    print(f"Brief: {result.brief.system_description}")
    print(f"Metric: {result.brief.primary_metric} | "
          f"{result.brief.current_value} → {result.brief.target_value}")
    print()

    print("─── Queries generated ────────────────────────────────────────────")
    for q in result.queries:
        print(f"  [{q.query_type:28s}] {q.text}")
    print()

    if result.thin_literature:
        print("⚠  THIN LITERATURE WARNING")
        print(f"   {result.thin_literature_reason}")
        print()

    print(f"─── Stats ────────────────────────────────────────────────────────")
    print(f"  Fetched:       {result.total_fetched}")
    print(f"  After dedup:   {result.total_after_dedup}")
    print(f"  After filters: {result.total_after_filter}")
    print(f"  Returned:      {len(result.ranked_papers)}")
    print()

    print("─── Top Recommendations ──────────────────────────────────────────")
    for rank, paper in enumerate(result.ranked_papers, 1):
        score_str = f"[score {paper.rerank_score:.1f}/10]" if paper.rerank_score is not None else ""
        year_str = str(paper.year) if paper.year else "year unknown"
        citations_str = f"{paper.citation_count} citations" if paper.citation_count else "citations N/A"
        print(f"\n  #{rank} {score_str}")
        print(f"  Title:     {paper.title}")
        print(f"  Authors:   {', '.join(paper.authors[:3])}{'…' if len(paper.authors) > 3 else ''}")
        print(f"  Meta:      {year_str} | {citations_str} | {paper.source}")
        if paper.venue:
            print(f"  Venue:     {paper.venue}")
        if paper.url:
            print(f"  URL:       {paper.url}")
        if paper.pdf_url:
            print(f"  PDF:       {paper.pdf_url}")
        if paper.rerank_rationale:
            print(f"  Why:       {paper.rerank_rationale}")
        if paper.abstract:
            preview = paper.abstract[:300] + ("…" if len(paper.abstract) > 300 else "")
            print(f"  Abstract:  {preview}")

    print("\n" + "=" * 70 + "\n")


def _save_results(result, output_path: str | None, cfg) -> None:
    """Serialize SearchResult to JSON and write to file."""
    # Build output path
    if output_path:
        out = Path(output_path)
    else:
        results_dir = Path(cfg.output.results_dir)
        results_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = results_dir / f"{timestamp}_search_results.json"

    # Serialize (dataclasses → dict)
    payload = _serialise(result)

    indent = 2 if cfg.output.pretty_json else None
    with open(out, "w") as f:
        json.dump(payload, f, indent=indent, ensure_ascii=False)

    logger.info("Results saved to: %s", out)
    print(f"  Full results saved to: {out}\n")


def _serialise(obj):
    """Recursively convert dataclasses / lists to JSON-safe types."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _serialise(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, list):
        return [_serialise(i) for i in obj]
    if isinstance(obj, Path):
        return str(obj)
    return obj


if __name__ == "__main__":
    main()
