"""
experiments/single_shot_critic/run_experiment.py
================================================
Top-level entry point for the single-shot critic experiment.

Runs the full experiment on 3 papers (short / medium / long) by default,
then prints the diff report for each.

Usage:
  cd "Baseline testing/experiments/single_shot_critic"
  python run_experiment.py                          # default 3 papers
  python run_experiment.py short medium             # subset
  python run_experiment.py zipcache gear rocketkv   # explicit slugs
  python run_experiment.py /abs/path/to/paper_dir   # direct path
  python run_experiment.py --report-only            # skip LLM calls, just print reports
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent.parent

for p in [str(_ROOT), str(_HERE)]:
    if p not in sys.path:
        sys.path.insert(0, p)

DEFAULT_PAPERS = ["short", "medium", "long"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run single-shot critic experiment.")
    parser.add_argument(
        "papers",
        nargs="*",
        default=DEFAULT_PAPERS,
        help="Paper slugs or paths. Defaults to: short medium long",
    )
    parser.add_argument(
        "--output-dir",
        default=str(_ROOT / "outputs"),
        help="Where to save comparison JSONs (default: outputs/)",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Skip LLM calls; just print diff reports for existing *_comparison.json files.",
    )
    parser.add_argument(
        "--patterns-markdown",
        default=str(_ROOT / "ICLR_dataset" / "general_review_patterns_from_dump.md"),
        help="Shared markdown file used as the review-pattern calibration block for both experiment arms.",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)

    if args.report_only:
        # ── Report only ──
        from diff_report import main as print_reports
        files = sorted(output_dir.glob("*_comparison.json"))
        if not files:
            logger.error("No *_comparison.json found in %s", output_dir)
            sys.exit(1)
        print_reports(files)
        return

    # ── Full experiment ──
    from compare_experiments import compare_paper, resolve_paper_dir
    from diff_report import render_report
    import json

    failed = []
    comparisons = []

    for paper_arg in args.papers:
        try:
            paper_dir = resolve_paper_dir(paper_arg)
            logger.info("Running experiment for: %s", paper_dir.name)
            comparison = compare_paper(paper_dir, output_dir, args.patterns_markdown)
            comparisons.append(comparison)
        except Exception as exc:
            logger.error("FAILED for '%s': %s", paper_arg, exc, exc_info=True)
            failed.append(paper_arg)

    # ── Print reports ──
    print("\n\n")
    print("=" * 70)
    print("  EXPERIMENT RESULTS — PROD vs SINGLE-SHOT CRITIC")
    print(f"  Papers: {args.papers}")
    print("=" * 70)

    for comparison in comparisons:
        print(render_report(comparison))

    if failed:
        logger.error("Failed papers: %s", failed)
        sys.exit(1)


if __name__ == "__main__":
    main()
