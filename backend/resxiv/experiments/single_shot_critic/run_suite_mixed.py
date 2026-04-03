#!/usr/bin/env python3
"""
run_suite_mixed.py
==================
Mixed-tier suite: 6 accepted + 2 conditional + 2 rejected papers (10 total).
Runs the same 3 critics as suite_9papers:
  1. GPT-5.4 vanilla          (A)
  2. Claude Opus 4.6 vanilla  (O)
  3. Enhanced two-pass v3     (E3)  -- includes DATASET & DEPLOYMENT AUDIT

Output: outputs/suite_mixed/<safe_title>.txt (one file per paper)
Ground truth decision tier is embedded in each .txt for calibration analysis.

Usage:
    # Dry run — checks paths, PDF parsing, API key presence; no LLM calls
    conda run -n resxiv python experiments/single_shot_critic/run_suite_mixed.py --dry-run

    # Full run
    conda run -n resxiv python experiments/single_shot_critic/run_suite_mixed.py

    # Single paper (by index 0-9)
    conda run -n resxiv python experiments/single_shot_critic/run_suite_mixed.py --paper 0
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
# Resolve repo root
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
# Paper list — (folder_name, tier)
# 6 accepted + 2 conditional + 2 rejected = 10 total
# ---------------------------------------------------------------------------
DATA_BASE = REPO_ROOT / "ICLR_dataset" / "data"

PAPER_LIST = [
    # ---- ACCEPTED (6) ----
    ("GraphPlanner Graph Memory-Augmented Agentic Routing for Multi-Agent LLMs",           "accepted"),
    ("DESIGNER Design-Logic-Guided Multidisciplinary Data Synthesis for LLM Reasoning",    "accepted"),
    ("FATE A Formal Benchmark Series for Frontier Algebra of Multiple Difficulty Levels",  "accepted"),
    ("Resisting Contextual Interference in RAG via Parametric-Knowledge Reinforcement",    "accepted"),
    ("SwiReasoning Switch-Thinking in Latent and Explicit for Pareto-Superior Reasoning LLMs", "accepted"),
    ("Reforming the Mechanism Editing Reasoning Patterns in LLMs with Circuit Reshaping",  "accepted"),

    # ---- CONDITIONAL ACCEPT (2) ----
    ("Watch your steps Dormant Adversarial Behaviors that Activate upon LLM Finetuning",  "conditional"),
    ("Towards Personalized Deep Research Benchmarks and Evaluations",                      "conditional"),

    # ---- REJECTED (2) ----
    ("CommandSans Securing AI Agents with Surgical Precision Prompt Sanitization",         "rejected"),
    ("RPS Information Elicitation with Reinforcement Prompt Selection",                    "rejected"),
]

OUTPUT_DIR = REPO_ROOT / "outputs" / "suite_mixed"
SEPARATOR  = "\n" + "=" * 80 + "\n"

# ---------------------------------------------------------------------------
# Rate-limit guard
# ---------------------------------------------------------------------------
OPUS_MAX_TOKENS       = 20000
GPT_MAX_TOKENS        = 20000
E3_MAX_TOKENS         = 20000
OPUS_INTER_CALL_SLEEP = 65   # seconds


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def safe_title(title: str) -> str:
    return "".join(c if c.isalnum() or c in " _-" else "_" for c in title)[:80].strip()


def paper_dir_path(folder: str, tier: str) -> Path:
    return DATA_BASE / tier / folder


def load_human_reviews(paper_dir: Path, tier: str) -> str:
    parts = [f"=== DECISION TIER: {tier.upper()} ==="]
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


def output_txt_path(folder: str) -> Path:
    return OUTPUT_DIR / f"{safe_title(folder)}.txt"


def already_done(folder: str) -> bool:
    p = output_txt_path(folder)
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

def dry_run_paper(folder: str, tier: str) -> bool:
    ok = True
    paper_dir = paper_dir_path(folder, tier)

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
            pj = pdf_to_paper_json(pdf_path, folder)
            sections = len([k for k in pj if k != "_meta"])
            paper_hash = hash_paper_json(pj)
            log.info("  [PDF OK ] hash=%s  sections=%d", paper_hash, sections)
        except Exception as e:
            log.error("  [PDF ERR] %s", e)
            ok = False

    return ok


def dry_run_all(papers: list) -> bool:
    log.info("\n%s", "=" * 60)
    log.info("DRY RUN — %d papers (6 accepted / 2 conditional / 2 rejected)", len(papers))
    log.info("%s\n", "=" * 60)

    api_keys = load_api_keys()
    for provider, key in api_keys.items():
        masked = ("%.4s..." % key) if key else "MISSING ✗"
        log.info("[API KEY] %-12s : %s", provider, masked)

    all_ok = True
    for i, (folder, tier) in enumerate(papers, 1):
        log.info("\n[%d/%d] [%s] %s", i, len(papers), tier.upper(), folder)
        ok = dry_run_paper(folder, tier)
        all_ok = all_ok and ok
        log.info("  => %s", "PASS ✓" if ok else "FAIL ✗")

    log.info("\n%s", "=" * 60)
    log.info(
        "DRY RUN RESULT: %s",
        "ALL PASS ✓  — safe to run full suite" if all_ok else "FAILURES DETECTED ✗ — fix above before running",
    )
    log.info("%s\n", "=" * 60)
    return all_ok


# ---------------------------------------------------------------------------
# Full run for one paper
# ---------------------------------------------------------------------------

def run_paper(folder: str, tier: str) -> None:
    paper_dir = paper_dir_path(folder, tier)
    pdf_path  = paper_dir / "paper.pdf"
    meta_path = paper_dir / "metadata.json"
    abs_path  = paper_dir / "abstract.txt"

    log.info("=" * 60)
    log.info("PAPER: %s  [%s]", folder, tier.upper())
    log.info("=" * 60)

    title = folder
    if meta_path.exists():
        try:
            meta  = json.loads(meta_path.read_text(encoding="utf-8"))
            title = meta.get("title", folder)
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
    opus_hits = list(json_cache.glob(f"{paper_hash}_anthropic_claude-opus-4-6_vanilla.json"))
    if opus_hits:
        log.info("[2/3] Opus vanilla from cache: %s", opus_hits[0].name)
        results["opus_vanilla"] = json.loads(opus_hits[0].read_text(encoding="utf-8"))
    else:
        log.info("[2/3] Claude Opus 4.6 vanilla (full output)...")
        t0 = time.time()
        try:
            results["opus_vanilla"] = analyze_vanilla(
                paper_json, provider="anthropic", model="claude-opus-4-6",
                output_dir=str(json_cache), max_tokens=OPUS_MAX_TOKENS,
            )
            elapsed = time.time() - t0
            log.info("      done %.1fs", elapsed)
            remaining = OPUS_INTER_CALL_SLEEP - elapsed
            if remaining > 0:
                log.info("      Opus TPM cooldown: sleeping %.0fs...", remaining)
                time.sleep(remaining)
        except Exception as e:
            errors["opus_vanilla"] = str(e)
            log.error("      FAILED: %s", e)

    # ---- 3. E3 ----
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
    out_txt = output_txt_path(folder)
    lines = [
        f"PAPER: {folder}",
        f"TIER:  {tier.upper()}",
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
    lines.append(load_human_reviews(paper_dir, tier))

    out_txt.write_text("\n".join(lines), encoding="utf-8")
    log.info("Saved: %s  (%.1f KB)", out_txt.name, out_txt.stat().st_size / 1024)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Run mixed-tier critique suite (10 papers)")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Check all paths + PDF parsing + API keys without calling any LLM",
    )
    parser.add_argument(
        "--paper", type=int, default=None, metavar="INDEX",
        help="Run only paper at this 0-based index (0-9)",
    )
    args = parser.parse_args()

    papers = PAPER_LIST
    if args.paper is not None:
        if not (0 <= args.paper < len(papers)):
            log.error("--paper must be 0-%d", len(papers) - 1)
            sys.exit(1)
        papers = [papers[args.paper]]
        log.info("Single-paper mode: [%d] %s [%s]", args.paper, papers[0][0], papers[0][1])

    if args.dry_run:
        ok = dry_run_all(papers)
        sys.exit(0 if ok else 1)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    total_start = time.time()
    skipped = 0
    for i, (folder, tier) in enumerate(papers, 1):
        log.info("\n### Paper %d / %d  [%s] ###", i, len(papers), tier.upper())
        if already_done(folder):
            log.info("SKIP (already complete): %s", folder)
            skipped += 1
            continue
        run_paper(folder, tier)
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
