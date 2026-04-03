"""
deep_analysis/main.py
======================
CLI entry point for the deep_analysis module.

Usage:
  python -m deep_analysis.main --input paper.json [--domain auto] [--config config.yaml]

Or call `analyze_paper_from_file` directly from other Python modules.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from .analyzer import analyze_paper, load_config


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def _setup_logging(level: str = "INFO", log_file: str | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        handlers=handlers,
    )


# ---------------------------------------------------------------------------
# Public function (for use by the orchestrator)
# ---------------------------------------------------------------------------

def analyze_paper_from_file(
    input_path: str | Path,
    domain: str = "auto",
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Load a paper JSON from disk and run the full five-pass analysis.

    Parameters
    ----------
    input_path  : path to the {section: text} JSON file
    domain      : domain hint (auto | nlp_generation | retrieval_rag | rl | ...)
    config_path : optional override for config.yaml location

    Returns
    -------
    dict  — full analysis result
    """
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Input JSON not found: {input_path}")

    with open(input_path, "r", encoding="utf-8") as fh:
        paper_json: dict[str, Any] = json.load(fh)

    config = load_config(config_path)
    return analyze_paper(paper_json, config=config, domain=domain)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deep_analysis",
        description="ResXiv — Deep Adversarial Paper Analysis Engine (5-pass)",
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to the paper JSON file (section → text mapping).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Path to write the full analysis JSON result. "
             "Defaults to <input_stem>_analysis.json.",
    )
    parser.add_argument(
        "--domain",
        default="auto",
        help="Research domain hint: auto | nlp_generation | retrieval_rag | rl | "
             "classification | vision | llm | general. Default: auto.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to config.yaml. Defaults to deep_analysis/config.yaml.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log verbosity. Default: INFO.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    # Setup logging (use config if available)
    try:
        cfg = load_config(args.config)
        log_cfg = cfg.get("logging", {})
        _setup_logging(
            level=log_cfg.get("level", args.log_level),
            log_file=log_cfg.get("log_file"),
        )
    except Exception:  # noqa: BLE001
        _setup_logging(level=args.log_level)

    logger = logging.getLogger(__name__)

    try:
        result = analyze_paper_from_file(
            input_path=args.input,
            domain=args.domain,
            config_path=args.config,
        )

        # Determine output path
        output_path = args.output
        if output_path is None:
            stem = Path(args.input).stem
            output_path = str(Path(args.input).parent / f"{stem}_analysis.json")

        with open(output_path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)

        logger.info("Analysis complete. Result written to: %s", output_path)

        # Print executive summary to stdout
        synthesis = result.get("synthesis", {})
        print("\n" + "=" * 70)
        print("EXECUTIVE SUMMARY")
        print("=" * 70)
        print(f"Signal Quality   : {synthesis.get('signal_quality', 'N/A')}")
        print(f"Prod. Viability  : {synthesis.get('production_viability', 'N/A')}")
        print(f"Recommendation   : {synthesis.get('recommendation', 'N/A')}")
        print(f"Top Limitation   : {synthesis.get('top_hidden_limitation', 'N/A')}")
        print()
        print(synthesis.get("executive_summary", ""))
        print("=" * 70 + "\n")

        return 0

    except Exception as exc:  # noqa: BLE001
        logger.error("Deep analysis failed: %s", exc, exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
