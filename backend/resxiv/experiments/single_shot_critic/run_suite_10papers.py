#!/usr/bin/env python3
"""
run_suite_10papers.py
=====================
For each of 9 ICLR oral papers, run:
  1. GPT-5.4 vanilla          (A)
  2. Claude Opus 4.6 vanilla  (O)
  3. Enhanced two-pass v3     (E3)  -- includes DATASET & DEPLOYMENT AUDIT
Then dump all results + human reviews into a single .txt file per paper under
outputs/suite_9papers/<safe_title>.txt

Usage:
    # Dry run — checks paths, PDF parsing, API key presence; no LLM calls
    conda run -n resxiv python experiments/single_shot_critic/run_suite_10papers.py --dry-run

    # Full run
    conda run -n resxiv python experiments/single_shot_critic/run_suite_10papers.py

    # Single paper (by index 0-8, for testing)
    conda run -n resxiv python experiments/single_shot_critic/run_suite_10papers.py --paper 0
"""

import argparse
import json
import os
import sys
import time
import hashlib
import logging
import yaml
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Resolve repo root so we can import sibling modules
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from experiments.single_shot_critic.compare_experiments import pdf_to_paper_json
from experiments.single_shot_critic.vanilla_flaw_finder import analyze_vanilla
from experiments.single_shot_critic.enhanced_two_pass import run_enhanced_two_pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 9 papers (diverse domains; excludes the DPO paper already analysed)
# ---------------------------------------------------------------------------
PAPER_DIRS = [
    "MemAgent Reshaping Long-Context LLM with Multi-Conv RL-based Memory Agent",
    "SafeDPO A Simple Approach to Direct Preference Optimization with Enhanced Safety",
    "OpenThoughts Data Recipes for Reasoning Models",
    "WebDevJudge Evaluating MLLMs as Critiques for Web Development Quality",
    "Whats In My Human Feedback Learning Interpretable Descriptions of Preference Data",
    "Token-Importance Guided Direct Preference Optimization",
    "GEPA Reflective Prompt Evolution Can Outperform Reinforcement Learning",
    "Speculative Actions A Lossless Framework for Faster AI Agents",
    "Semi-Supervised Preference Optimization with Limited Feedback",
]

ORAL_BASE  = REPO_ROOT / "ICLR_dataset" / "data" / "oral"
OUTPUT_DIR = REPO_ROOT / "outputs" / "suite_9papers"
SEPARATOR  = "\n" + "=" * 80 + "\n"

# ---------------------------------------------------------------------------
# Rate-limit guard (NO token caps — full output always)
# ---------------------------------------------------------------------------
# Anthropic Opus: 30K output tokens/min on the default tier.
# A full 16K-token response consumes the entire minute's budget in one shot.
# We therefore wait a full 65s after each Opus call completes before moving
# to the next paper (65s > 60s to absorb clock skew).  No output is capped.
OPUS_MAX_TOKENS  = 20000
GPT_MAX_TOKENS   = 20000
E3_MAX_TOKENS    = 20000

# Seconds to wait after an Opus call so the TPM window resets.
# 16K output tokens at 30K TPM = ~32s consumed; we wait 65s for full safety.
OPUS_INTER_CALL_SLEEP = 65  # seconds


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def safe_title(title: str) -> str:
    """Filesystem-safe filename from paper title (max 80 chars)."""
    return "".join(c if c.isalnum() or c in " _-" else "_" for c in title)[:80].strip()


def load_human_reviews(paper_dir: Path) -> str:
    parts = []
    for fname, label in [
        ("decision.json",    "DECISION"),
        ("meta_review.json", "META REVIEW"),
        ("reviews.json",     "REVIEWS"),
    ]:
        fpath = paper_dir / fname
        if fpath.exists():
            parts.append(f"=== {label} ===\n{fpath.read_text(encoding='utf-8')}")
    return "\n\n".join(parts) if parts else "(no human reviews found)"


def extract_text(result: dict, method: str) -> str:
    """Pull the main critique text out of a result dict."""
    try:
        if method in ("gpt_vanilla", "opus_vanilla"):
            provider = "openai" if method == "gpt_vanilla" else "anthropic"
            return result["critique"]["critiques"][provider]["text"]
        else:  # e3
            return result["pass2_review"]["text"]
    except (KeyError, TypeError) as e:
        return f"(could not extract text: {e})\n{json.dumps(result, indent=2)[:2000]}"


def hash_paper_json(paper_json: dict) -> str:
    serialised = json.dumps(paper_json, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialised.encode()).hexdigest()[:16]


def output_txt_path(paper_name: str) -> Path:
    return OUTPUT_DIR / f"{safe_title(paper_name)}.txt"


def already_done(paper_name: str) -> bool:
    """Return True if this paper's .txt already contains all 3 method sections.
    Used to skip re-running papers on a resumed run (saves money)."""
    p = output_txt_path(paper_name)
    if not p.exists():
        return False
    text = p.read_text(encoding="utf-8")
    required = [
        "=== GPT-5.4 VANILLA (A) ===",
        "=== CLAUDE OPUS 4.6 VANILLA (O) ===",
        "=== E3 (ENHANCED TWO-PASS V3",
        "=== HUMAN REVIEWS ===",
    ]
    return all(marker in text for marker in required)


def load_api_keys() -> dict:
    """Return {'openai': key, 'anthropic': key} from config.yaml or env."""
    cfg_path = REPO_ROOT / "deep_analysis" / "config.yaml"
    keys = {}
    if cfg_path.exists():
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        api_keys = cfg.get("api_keys", {})
        keys["openai"]    = api_keys.get("openai", os.environ.get("OPENAI_API_KEY", ""))
        keys["anthropic"] = api_keys.get("anthropic", os.environ.get("ANTHROPIC_API_KEY", ""))
    else:
        keys["openai"]    = os.environ.get("OPENAI_API_KEY", "")
        keys["anthropic"] = os.environ.get("ANTHROPIC_API_KEY", "")
    return keys


# ---------------------------------------------------------------------------
# Dry-run check
# ---------------------------------------------------------------------------

def dry_run_paper(paper_name: str) -> bool:
    """Check all prerequisites for one paper without making any LLM calls."""
    ok = True
    paper_dir = ORAL_BASE / paper_name

    if not paper_dir.exists():
        log.error("  [MISSING DIR]  %s", paper_dir)
        return False

    for fname in ("paper.pdf", "abstract.txt", "reviews.json", "decision.json", "metadata.json"):
        fpath = paper_dir / fname
        status = "OK     " if fpath.exists() else "MISSING"
        if not fpath.exists():
            ok = False
        log.info("  [%s] %s", status, fname)

    pdf_path = paper_dir / "paper.pdf"
    if pdf_path.exists():
        try:
            pj = pdf_to_paper_json(pdf_path, paper_name)
            sections = len([k for k in pj if k != "_meta"])
            paper_hash = hash_paper_json(pj)
            log.info("  [PDF OK ] hash=%s  sections=%d", paper_hash, sections)
        except Exception as e:
            log.error("  [PDF ERR] %s", e)
            ok = False

    return ok


def dry_run_all(papers: list) -> bool:
    log.info("\n%s", "=" * 60)
    log.info("DRY RUN — %d papers", len(papers))
    log.info("%s\n", "=" * 60)

    api_keys = load_api_keys()
    for provider, key in api_keys.items():
        masked = ("%.4s..." % key) if key else "MISSING ✗"
        log.info("[API KEY] %-12s : %s", provider, masked)

    all_ok = True
    for i, name in enumerate(papers, 1):
        log.info("\n[%d/%d] %s", i, len(papers), name)
        ok = dry_run_paper(name)
        all_ok = all_ok and ok
        log.info("  => %s", "PASS ✓" if ok else "FAIL ✗")

    log.info("\n%s", "=" * 60)
    log.info("DRY RUN RESULT: %s", "ALL PASS ✓  — safe to run full suite" if all_ok else "FAILURES DETECTED ✗ — fix above before running full suite")
    log.info("%s\n", "=" * 60)
    return all_ok


# ---------------------------------------------------------------------------
# Full run for one paper
# ---------------------------------------------------------------------------

def run_paper(paper_name: str) -> None:
    paper_dir  = ORAL_BASE / paper_name
    pdf_path   = paper_dir / "paper.pdf"
    meta_path  = paper_dir / "metadata.json"
    abs_path   = paper_dir / "abstract.txt"

    log.info("=" * 60)
    log.info("PAPER: %s", paper_name)
    log.info("=" * 60)

    title = paper_name
    if meta_path.exists():
        try:
            meta  = json.loads(meta_path.read_text(encoding="utf-8"))
            title = meta.get("title", paper_name)
        except Exception:
            pass

    log.info("Parsing PDF...")
    paper_json  = pdf_to_paper_json(pdf_path, title)
    paper_hash  = hash_paper_json(paper_json)
    abstract    = abs_path.read_text(encoding="utf-8").strip() if abs_path.exists() else ""
    log.info("Hash: %s | sections: %d", paper_hash, len([k for k in paper_json if k != "_meta"]))

    results, errors = {}, {}
    json_cache = OUTPUT_DIR / "json_cache"
    json_cache.mkdir(parents=True, exist_ok=True)

    # ---- 1. GPT-5.4 vanilla ----
    # Check json_cache for an existing run first (hash-keyed, so safe to reuse)
    gpt_hits = list(json_cache.glob(f"{paper_hash}_openai_gpt-5.4_vanilla.json"))
    if gpt_hits:
        log.info("[1/3] GPT vanilla from cache: %s", gpt_hits[0].name)
        results["gpt_vanilla"] = json.loads(gpt_hits[0].read_text(encoding="utf-8"))
    else:
        log.info("[1/3] GPT-5.4 vanilla...")
        t0 = time.time()
        try:
            results["gpt_vanilla"] = analyze_vanilla(
                paper_json, provider="openai", model="gpt-5.4",
                output_dir=str(json_cache), max_tokens=GPT_MAX_TOKENS,
            )
            log.info("      done %.1fs", time.time() - t0)
        except Exception as e:
            errors["gpt_vanilla"] = str(e)
            log.error("      FAILED: %s", e)

    # ---- 2. Opus 4.6 vanilla ----
    # Cap at OPUS_MAX_TOKENS (8K) to stay under the 30K output-token/min limit.
    # Also check cache — Opus is the most expensive call.
    opus_hits = list(json_cache.glob(f"{paper_hash}_anthropic_claude-opus-4-6_vanilla.json"))
    if opus_hits:
        log.info("[2/3] Opus vanilla from cache: %s", opus_hits[0].name)
        results["opus_vanilla"] = json.loads(opus_hits[0].read_text(encoding="utf-8"))
    else:
        log.info("[2/3] Claude Opus 4.6 vanilla (full output, no cap)...")
        t0 = time.time()
        try:
            results["opus_vanilla"] = analyze_vanilla(
                paper_json, provider="anthropic", model="claude-opus-4-6",
                output_dir=str(json_cache), max_tokens=OPUS_MAX_TOKENS,
            )
            elapsed = time.time() - t0
            log.info("      done %.1fs", elapsed)
            # Enforce minimum gap to the NEXT Opus call (TPM guard)
            remaining = OPUS_INTER_CALL_SLEEP - elapsed
            if remaining > 0:
                log.info("      Opus TPM cooldown: sleeping %.0fs...", remaining)
                time.sleep(remaining)
        except Exception as e:
            errors["opus_vanilla"] = str(e)
            log.error("      FAILED: %s", e)

    # ---- 3. E3 ----
    # Check both the suite json_cache and the standalone v3 output dir
    e3_cache_dir = REPO_ROOT / "outputs" / "enhanced_two_pass_v3"
    e3_hits = (
        list(json_cache.glob(f"{paper_hash}_*_enhanced_two_pass.json")) +
        (list(e3_cache_dir.glob(f"{paper_hash}_*_enhanced_two_pass.json")) if e3_cache_dir.exists() else [])
    )
    if e3_hits:
        log.info("[3/3] E3 from cache: %s", e3_hits[0].name)
        results["e3"] = json.loads(e3_hits[0].read_text(encoding="utf-8"))
    else:
        log.info("[3/3] E3 running (max_tokens=%d)...", E3_MAX_TOKENS)
        t0 = time.time()
        try:
            results["e3"] = run_enhanced_two_pass(
                paper_json=paper_json, abstract=abstract,
                provider="openai", model="gpt-5.4",
                output_dir=str(json_cache),
                max_tokens=E3_MAX_TOKENS,
            )
            log.info("      done %.1fs", time.time() - t0)
        except Exception as e:
            errors["e3"] = str(e)
            log.error("      FAILED: %s", e)

    # ---- Write .txt dump ----
    out_txt = OUTPUT_DIR / f"{safe_title(paper_name)}.txt"
    lines = [
        f"PAPER: {paper_name}",
        f"HASH:  {paper_hash}",
        f"RUN:   {datetime.now(timezone.utc).isoformat()}",
    ]

    METHOD_LABELS = {
        "gpt_vanilla":  "GPT-5.4 VANILLA (A)",
        "opus_vanilla": "CLAUDE OPUS 4.6 VANILLA (O)",
        "e3":           "E3 (ENHANCED TWO-PASS V3 + DATASET & DEPLOYMENT AUDIT)",
    }

    for key, label in METHOD_LABELS.items():
        lines.append(SEPARATOR)
        lines.append(f"=== {label} ===")
        lines.append(SEPARATOR)
        if key in errors and key not in results:
            lines.append(f"ERROR: {errors[key]}")
        elif key in results:
            lines.append(extract_text(results[key], key))
        else:
            lines.append("(not run)")

    lines.append(SEPARATOR)
    lines.append("=== HUMAN REVIEWS ===")
    lines.append(SEPARATOR)
    lines.append(load_human_reviews(paper_dir))

    out_txt.write_text("\n".join(lines), encoding="utf-8")
    log.info("Saved: %s  (%.1f KB)", out_txt.name, out_txt.stat().st_size / 1024)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Run 9-paper critique suite")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Check all paths + PDF parsing + API keys without calling any LLM",
    )
    parser.add_argument(
        "--paper", type=int, default=None, metavar="INDEX",
        help="Run only paper at this 0-based index (useful for single-paper test)",
    )
    args = parser.parse_args()

    papers = PAPER_DIRS
    if args.paper is not None:
        if not (0 <= args.paper < len(papers)):
            log.error("--paper must be 0-%d", len(papers) - 1)
            sys.exit(1)
        papers = [papers[args.paper]]
        log.info("Single-paper mode: [%d] %s", args.paper, papers[0])

    if args.dry_run:
        ok = dry_run_all(papers)
        sys.exit(0 if ok else 1)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    total_start = time.time()
    skipped = 0
    for i, name in enumerate(papers, 1):
        log.info("\n### Paper %d / %d ###", i, len(papers))
        if already_done(name):
            log.info("SKIP (already complete): %s", name)
            skipped += 1
            continue
        run_paper(name)
        # Small inter-paper gap so GPT doesn't accumulate RPM pressure either
        if i < len(papers):
            log.info("Inter-paper pause: 10s...")
            time.sleep(10)
    log.info(
        "\nAll done in %.1f minutes. (%d run, %d skipped)",
        (time.time() - total_start) / 60,
        len(papers) - skipped,
        skipped,
    )


if __name__ == "__main__":
    main()
