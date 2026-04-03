"""
experiments/single_shot_critic/compare_experiments.py
======================================================
Runs BOTH analysis arms on one paper and saves a comparison JSON.

  Arm A (prod)       — deep_analysis.analyze_paper(), model forced to EXPERIMENT_MODEL
  Arm B (singleshot) — analyzer_singleshot.analyze_single_shot(), same model

Output:  outputs/<hash>_comparison.json
Schema:
  {
    "paper_hash": str,
    "title": str,
    "paper_dir": str,
    "model": str,
    "prod": { <full analyze_paper result> + "elapsed_sec" },
    "singleshot": { <full analyze_single_shot result> + "elapsed_sec" }
  }

Usage (direct):
  python compare_experiments.py <path/to/paper_dir>
  python compare_experiments.py zipcache rocketkv gear    # short slugs
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Path setup — make project root importable from anywhere
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent                    # experiments/single_shot_critic/
_ROOT = _HERE.parent.parent                                # Baseline testing/
_EXPT = _HERE                                              # same folder for relative imports

for p in [str(_ROOT), str(_EXPT)]:
    if p not in sys.path:
        sys.path.insert(0, p)

# ---------------------------------------------------------------------------
# Experiment model — single source of truth; both arms use this
# ---------------------------------------------------------------------------
from analyzer_singleshot import EXPERIMENT_MODEL, EXPERIMENT_PROVIDER
from analyzer_singleshot import _load_patterns_markdown, DEFAULT_PATTERNS_MARKDOWN

# Known paper slugs → full download folder names (partial match is fine)
PAPER_SLUGS = {
    "short":    "compression_method_matters_benchmark",
    "medium":   "zipcache_accurate_and_efficient_kv",
    "long":     "gear_an_efficient_kv_cache_compression",
    # Allow direct slug lookup by keyword
    "zipcache": "zipcache_accurate_and_efficient_kv",
    "gear":     "gear_an_efficient_kv_cache_compression",
    "rocketkv": "rocketkv_accelerating_long-context",
    "chunkkv":  "chunkkv_semantic-preserving",
}


def resolve_paper_dir(arg: str) -> Path:
    """
    Accept either:
      - An absolute/relative path to a paper folder
      - A short slug (see PAPER_SLUGS above)
      - A partial folder name (prefix match in downloads/)
    """
    # Direct path
    p = Path(arg)
    if p.exists() and p.is_dir():
        return p.resolve()

    # Slug lookup
    slug_key = arg.lower()
    if slug_key in PAPER_SLUGS:
        fragment = PAPER_SLUGS[slug_key]
    else:
        fragment = slug_key

    downloads = _ROOT / "downloads"
    matches = [d for d in downloads.iterdir() if d.is_dir() and fragment in d.name.lower()]
    if not matches:
        raise FileNotFoundError(f"No download folder matching '{fragment}' in {downloads}")
    if len(matches) > 1:
        logger.warning("Multiple matches for '%s': %s — using first", fragment, [m.name for m in matches])
    return matches[0]


def load_api_key() -> str:
    """Load OpenAI key: env → deep_analysis/config.yaml."""
    import os, yaml
    key = os.environ.get("OPENAI_API_KEY", "")
    if key:
        return key
    try:
        cfg = yaml.safe_load((_ROOT / "deep_analysis" / "config.yaml").read_text())
        return cfg.get("api_keys", {}).get("openai", "")
    except Exception:
        return ""


def pdf_to_paper_json(pdf_path: Path, title: str) -> dict[str, Any]:
    """Extract text from PDF using the same logic as analysis_runner.py."""
    sys.path.insert(0, str(_ROOT))
    from search.analysis_runner import AnalysisEngine
    return AnalysisEngine._pdf_to_json(pdf_path, title)


def run_prod_arm(
    paper_json: dict[str, Any],
    api_key: str,
    output_dir: Path,
    patterns_markdown_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Run the production 2-pass taxonomy critique, but force EXPERIMENT_MODEL
    so the comparison is model-controlled.
    """
    from deep_analysis.analyzer import load_config, analyze_paper

    config = load_config()
    # Override model and provider to match experiment arm
    config["providers"] = [EXPERIMENT_PROVIDER]
    config["primary_model"] = EXPERIMENT_MODEL

    # Inject API key into the taxonomy_critic call via monkey-patching config
    # The taxonomy_critic reads from benchmark1 config; we override via env var.
    import os
    os.environ["OPENAI_API_KEY"] = api_key
    os.environ["BENCHMARK1_MODEL_OVERRIDE"] = EXPERIMENT_MODEL

    shared_patterns = _load_patterns_markdown(patterns_markdown_path)

    # Force the prod arm to use the same shared markdown block as the experiment arm.
    try:
        import deep_analysis.analyzer as da
        da.load_taxonomies = lambda: None
        da.build_taxonomy_block = lambda _taxonomies: shared_patterns
    except Exception as e:
        logger.warning("Could not patch prod taxonomy block: %s", e)

    t0 = time.time()
    result = analyze_paper(paper_json=paper_json, config=config)
    elapsed = time.time() - t0
    result["_arm_elapsed_sec"] = round(elapsed, 2)
    return result


def run_singleshot_arm(
    paper_json: dict[str, Any],
    api_key: str,
    output_dir: Path,
    patterns_markdown_path: str | Path | None = None,
) -> dict[str, Any]:
    from analyzer_singleshot import analyze_single_shot

    t0 = time.time()
    result = analyze_single_shot(
        paper_json=paper_json,
        api_key=api_key,
        output_dir=output_dir,
        model=EXPERIMENT_MODEL,
        provider=EXPERIMENT_PROVIDER,
        patterns_markdown_path=patterns_markdown_path,
    )
    elapsed = time.time() - t0
    result["_arm_elapsed_sec"] = round(elapsed, 2)
    return result


def compare_paper(
    paper_dir: Path,
    output_dir: Path | None = None,
    patterns_markdown_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Run both arms on a single paper dir and save comparison JSON.

    Returns the comparison dict.
    """
    if output_dir is None:
        output_dir = _ROOT / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)

    pdf_path = paper_dir / "paper.pdf"
    if not pdf_path.exists():
        raise FileNotFoundError(f"No paper.pdf in {paper_dir}")

    title = paper_dir.name.replace("_", " ").title()
    api_key = load_api_key()
    if not api_key:
        raise RuntimeError("No OpenAI API key found. Set OPENAI_API_KEY or add to deep_analysis/config.yaml.")

    logger.info("=" * 60)
    logger.info("Paper : %s", paper_dir.name)
    logger.info("Model : %s/%s", EXPERIMENT_PROVIDER, EXPERIMENT_MODEL)
    logger.info("Patterns markdown : %s", patterns_markdown_path or DEFAULT_PATTERNS_MARKDOWN)
    logger.info("=" * 60)

    # Extract text once, reuse for both arms
    logger.info("[PDF] Extracting text from %s ...", pdf_path.name)
    paper_json = pdf_to_paper_json(pdf_path, title)
    logger.info("[PDF] Done — %d chars", sum(len(v) for v in paper_json.values() if isinstance(v, str)))

    import hashlib
    paper_hash = hashlib.sha256(
        json.dumps(paper_json, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]

    # Check for cached comparison
    comparison_path = output_dir / f"{paper_hash}_comparison.json"
    if comparison_path.exists():
        with open(comparison_path) as f:
            cached = json.load(f)
        cached_prod_error = bool(cached.get("prod", {}).get("error"))
        cached_single_error = bool(cached.get("singleshot", {}).get("error"))
        if not cached_prod_error and not cached_single_error:
            logger.info("[CACHE] Found existing comparison: %s — skipping re-run.", comparison_path.name)
            return cached
        logger.info("[CACHE] Existing comparison has errors; re-running: %s", comparison_path.name)

    # Arm A: prod
    logger.info("[ARM A] Running PROD 2-pass taxonomy critique ...")
    try:
        prod_result = run_prod_arm(paper_json, api_key, output_dir, patterns_markdown_path)
        logger.info("[ARM A] Done in %.1fs", prod_result.get("_arm_elapsed_sec", 0))
    except Exception as e:
        logger.error("[ARM A] FAILED: %s", e)
        prod_result = {"error": str(e), "_arm_elapsed_sec": 0}

    # Arm B: single-shot
    logger.info("[ARM B] Running SINGLE-SHOT critic ...")
    try:
        singleshot_result = run_singleshot_arm(paper_json, api_key, output_dir, patterns_markdown_path)
        logger.info("[ARM B] Done in %.1fs", singleshot_result.get("_arm_elapsed_sec", 0))
    except Exception as e:
        logger.error("[ARM B] FAILED: %s", e)
        singleshot_result = {"error": str(e), "_arm_elapsed_sec": 0}

    comparison: dict[str, Any] = {
        "paper_hash": paper_hash,
        "title":      title,
        "paper_dir":  str(paper_dir),
        "model":      f"{EXPERIMENT_PROVIDER}/{EXPERIMENT_MODEL}",
        "prod":       prod_result,
        "singleshot": singleshot_result,
    }

    with open(comparison_path, "w", encoding="utf-8") as f:
        json.dump(comparison, f, indent=2, ensure_ascii=False)
    logger.info("[SAVED] %s", comparison_path)

    return comparison


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Run prod vs single-shot comparison on one or more papers."
    )
    parser.add_argument(
        "papers",
        nargs="+",
        help="Paper dir paths or slugs (short/medium/long/zipcache/gear/rocketkv/...)",
    )
    parser.add_argument(
        "--output-dir",
        default=str(_ROOT / "outputs"),
        help="Directory to save comparison JSONs (default: outputs/)",
    )
    parser.add_argument(
        "--patterns-markdown",
        default=str(DEFAULT_PATTERNS_MARKDOWN),
        help="Shared markdown file used as the review-pattern calibration block for both arms.",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    failed = []

    for paper_arg in args.papers:
        try:
            paper_dir = resolve_paper_dir(paper_arg)
            compare_paper(paper_dir, output_dir, args.patterns_markdown)
        except Exception as exc:
            logger.error("FAILED for '%s': %s", paper_arg, exc)
            failed.append(paper_arg)

    if failed:
        logger.error("Failed papers: %s", failed)
        sys.exit(1)
    else:
        logger.info("All papers completed successfully.")
