"""
experiments/single_shot_critic/gpt_seed_sonnet_expand.py
=========================================================
GPT-seeds-Sonnet-expands critic.

PASS 1 — GPT-5.4 vanilla breadth scan
  Model  : openai/gpt-5.4  (configurable via --seed-model)
  Input  : full paper text
  Output : vanilla POINTERS list (8-20 atomic bullets)
  Purpose: enumerate as many distinct flaw surfaces as possible

PASS 2 — Sonnet deep-expansion on GPT's pointers
  Model  : anthropic/claude-sonnet-4-6  (configurable via --expand-model)
  System : "You are a senior reviewer. GPT found these pointers as starting hints.
            Your job: expand each one with evidence, find what GPT missed,
            and produce the final authoritative POINTERS list."
  Input  : full paper text + GPT's raw POINTERS bullets injected into system
  Output : full structured review with expanded + new POINTERS

The hypothesis: GPT's breadth catches the surface; Sonnet's depth turns each
surface hint into a well-evidenced argument and discovers deeper flaws that
GPT gestures at but doesn't fully articulate.

Run with:
  conda run -n resxiv python experiments/single_shot_critic/gpt_seed_sonnet_expand.py \\
      "ICLR_dataset/data/oral/WebDevJudge Evaluating MLLMs as Critiques for Web Development Quality" \\
      --output-dir outputs/gpt_seed_sonnet_expand
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

DEFAULT_SEED_PROVIDER = "openai"
DEFAULT_SEED_MODEL    = "gpt-5.4"
DEFAULT_EXPAND_PROVIDER = "anthropic"
DEFAULT_EXPAND_MODEL    = "claude-sonnet-4-6"
DEFAULT_MAX_TOKENS    = 16000

# ─────────────────────────────────────────────────────────────────────────────
# PASS 1 — GPT vanilla breadth scan (reuses vanilla_flaw_finder prompt)
# ─────────────────────────────────────────────────────────────────────────────

PASS1_SYSTEM = """\
You are a rigorous ML/AI research reviewer with deep subfield expertise.
You are fair, technical, and evidence-driven.
Your task: find the most important flaws, risks, unsupported claims, missing
validations, and domain-level issues in the paper.
Do not be hostile for the sake of it.
Do not assume generic benchmark criticisms are sufficient; actively consider
domain-specific concerns that a specialist would raise.
Support your points with concrete evidence from the paper when possible.
"""

PASS1_USER_TEMPLATE = """\
Review this ML/AI paper with one goal: find the most decision-relevant flaws.

Instructions:
- Be fair, technical, and domain-aware.
- Look for domain-specific issues a generic reviewer might miss.
- Focus on: unsupported claims, hidden assumptions, weak baselines, edge cases,
  confounds, missing validations, incorrect or overstated statements.

Return markdown with these sections exactly:
- ## CORE CLAIM
- ## MAIN RISKS
- ## DOMAIN-SPECIFIC CONCERNS
- ## MISSING VALIDATION
- ## SHARPEST FLAW
- ## ACCEPTANCE RECOMMENDATION
- ## POINTERS

For ## POINTERS:
- Output 8-20 bullets.
- Each bullet must contain exactly one concrete criticism or risk.
- Do not include praise.
- Do not merge multiple issues into one bullet.

In ## ACCEPTANCE RECOMMENDATION use this exact format:
**Score:** X/10
**Decision:** Accept / Borderline / Reject / Strong Reject
**Tier prediction:** oral / accepted / conditional / rejected
**Reasoning:** <1 sentence>

Paper title: {title}

Paper text:
{paper_text}
"""

# ─────────────────────────────────────────────────────────────────────────────
# PASS 2 — Sonnet deep expansion
# ─────────────────────────────────────────────────────────────────────────────

PASS2_SYSTEM_TEMPLATE = """\
You are a senior ML/AI conference reviewer writing a final authoritative review.
You are fair, technical, and evidence-driven.
Every criticism MUST be backed by a direct reference to a specific claim,
equation, table, section number, or quoted sentence from the paper.

A first-pass breadth scan (by a different model) produced the following
starting hints. These are NOT a complete list — treat them as seeds.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SEED POINTERS FROM FIRST-PASS SCAN
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{seed_pointers}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Your tasks:
1. For each seed pointer above, expand it into a fully evidenced argument —
   find the exact quote, table, equation, or section that supports or deepens it.
   If a seed pointer is wrong or unprovable from the paper, discard it.
2. Actively hunt beyond the seeds. Find flaws the first pass missed:
   math/logic errors, hidden confounds, scope overclaims, domain-specific
   blind spots, missing ablations, unjustified design choices.
3. Produce the final review below. The POINTERS section is the authoritative
   merged output — seeds confirmed + new finds.
"""

PASS2_USER_TEMPLATE = """\
Write the full structured review of this paper.
Follow every section below in order. Do not skip any section.
Every criticism MUST cite the specific text, table, equation, or section.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## TECHNICAL SUMMARY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Describe the paper's implementation in detail:
- **Method / Architecture:** exact components, algorithms, key equations (cite eq. numbers)
- **Datasets:** names, sizes, construction pipeline, filtering steps, any LLM involvement
- **Metrics:** what is measured, how aggregated, any thresholding logic
- **Experimental setup:** baselines, ablation structure, compute/hardware if stated
- **Key quantitative results:** specific numbers from tables the paper bases its claims on
~300-400 words.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## SEED EXPANSION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
For each seed pointer injected in your system prompt:
- Confirmed / Deepened: cite the exact evidence from the paper.
- Discarded: explain why it is not supportable from the text.
- Upgraded: if the seed is a weaker version of a sharper flaw, state the upgrade.
Use a numbered list matching the seed numbering.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## NEW FINDS (beyond seeds)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Flaws the first-pass scan missed. Each one must cite specific paper evidence.
Cover: math/logic errors, eval gaps, confounds, scope, domain-specific issues.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## SHARPEST FLAW
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
One paragraph. The single issue that most undermines the paper's core claim.
Direct reference to the paper required.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## ACCEPTANCE RECOMMENDATION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Score:** X/10
**Decision:** Accept / Borderline / Reject / Strong Reject
**Tier prediction:** oral / accepted / conditional / rejected
**Reasoning:** <1 sentence citing specific evidence>

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## POINTERS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Final merged list (confirmed seeds + new finds). Rules:
- 8-25 bullets.
- Each bullet = exactly one concrete criticism or risk.
- Every bullet MUST cite the specific text, table, equation, or section.
- No praise. No merged issues.
- Mark each as [seed] if confirmed from first pass, or [new] if discovered here.

Paper title: {title}

Paper text:
{paper_text}
"""

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _flatten_paper_json(paper_json: dict[str, Any]) -> str:
    parts: list[str] = []
    for section, text in paper_json.items():
        if section == "_meta":
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        parts.append(f"=== {section.upper()} ===\n{text.strip()}")
    return "\n\n".join(parts)


def _extract_title(paper_json: dict[str, Any]) -> str:
    meta = paper_json.get("_meta", {})
    title = meta.get("title") or meta.get("name") or ""
    if not title:
        for key in paper_json:
            if key != "_meta":
                title = key
                break
    return title or "unknown"


def _load_api_key(provider: str) -> str:
    import yaml
    env_map = {
        "openai":    "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini":    "GEMINI_API_KEY",
    }
    key = os.environ.get(env_map.get(provider, ""), "")
    if key:
        return key
    try:
        cfg = yaml.safe_load((_ROOT / "deep_analysis" / "config.yaml").read_text())
        return cfg.get("api_keys", {}).get(provider, "")
    except Exception:
        return ""


def _extract_pointers_block(text: str) -> str:
    """Extract the raw POINTERS bullets from a vanilla review."""
    m = re.search(r"##\s*POINTERS\s*\n([\s\S]+?)(?=\n##\s|\Z)", text, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return text.strip()


def _parse_synthesis(text: str) -> dict[str, Any]:
    sharpest_flaw = ""
    score_line = ""
    tier = ""
    rationale = ""

    m = re.search(r"##\s*SHARPEST FLAW.*?\n(.*?)(?=##|\Z)", text, re.DOTALL | re.IGNORECASE)
    if m:
        sharpest_flaw = m.group(1).strip().lstrip("- ").strip()

    m_rec = re.search(r"##\s*ACCEPTANCE RECOMMENDATION.*?\n(.*?)(?=##|\Z)", text, re.DOTALL | re.IGNORECASE)
    if m_rec:
        block = m_rec.group(1)
        sm = re.search(r"\*\*Score[:\*]*\s*([\d./]+)", block, re.IGNORECASE)
        tm = re.search(r"(?:Tier prediction|Decision)[:\*]*\s*([^\n]+)", block, re.IGNORECASE)
        rm = re.search(r"\*\*Reasoning[:\*]*\s*(.*?)(?=\n\*\*|\Z)", block, re.DOTALL | re.IGNORECASE)
        if sm:
            score_line = f"Score: {sm.group(1).strip()}"
        if tm:
            tier = tm.group(1).strip().strip("*- ")
        if rm:
            rationale = rm.group(1).strip()

    return {
        "signal_quality": tier or "see critique",
        "production_viability": score_line or "see critique",
        "top_hidden_limitation": sharpest_flaw or "see SHARPEST FLAW section",
        "falsifying_experiment": "",
        "weakness_sentences": [],
        "executive_summary": text[:2000] + ("…" if len(text) > 2000 else ""),
        "recommendation": tier or "see critique",
        "recommendation_rationale": rationale,
    }


def _save_json(data: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    logger.info("Saved: %s", path)


# ─────────────────────────────────────────────────────────────────────────────
# Core runner
# ─────────────────────────────────────────────────────────────────────────────

def run_gpt_seed_sonnet_expand(
    paper_json: dict[str, Any],
    seed_provider: str = DEFAULT_SEED_PROVIDER,
    seed_model: str = DEFAULT_SEED_MODEL,
    expand_provider: str = DEFAULT_EXPAND_PROVIDER,
    expand_model: str = DEFAULT_EXPAND_MODEL,
    output_dir: str | Path = "outputs/gpt_seed_sonnet_expand",
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    import hashlib
    from resxiv.core.llm_provider import LLMProvider

    serialised = json.dumps(paper_json, sort_keys=True, ensure_ascii=False)
    paper_hash = hashlib.sha256(serialised.encode()).hexdigest()[:16]
    title = _extract_title(paper_json)
    paper_text = _flatten_paper_json(paper_json)
    output_dir = Path(output_dir)
    run_ts = datetime.now(timezone.utc).isoformat()

    seed_api_key   = _load_api_key(seed_provider)
    expand_api_key = _load_api_key(expand_provider)

    # ── PASS 1: GPT vanilla breadth scan ─────────────────────────────────────
    logger.info(
        "PASS 1 (GPT seed scan) | hash=%s | model=%s/%s",
        paper_hash, seed_provider, seed_model,
    )
    seed_llm = LLMProvider(
        provider=seed_provider,
        model=seed_model,
        api_key=seed_api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )
    p1_user = PASS1_USER_TEMPLATE.format(title=title, paper_text=paper_text)
    t0 = time.time()
    seed_review_text = seed_llm.complete(
        system=PASS1_SYSTEM,
        user=p1_user,
        call_label="gpt_seed_pass1",
    )
    pass1_elapsed = round(time.time() - t0, 2)
    logger.info("PASS 1 done: %d chars in %.1fs", len(seed_review_text), pass1_elapsed)

    # Extract just the POINTERS block to inject as seeds
    seed_pointers_text = _extract_pointers_block(seed_review_text)
    seed_bullet_count = len([l for l in seed_pointers_text.splitlines() if l.strip().startswith("-")])
    logger.info("Extracted %d seed bullets from PASS 1", seed_bullet_count)

    # ── PASS 2: Sonnet deep expansion ─────────────────────────────────────────
    logger.info(
        "PASS 2 (Sonnet expansion) | model=%s/%s | seeds=%d",
        expand_provider, expand_model, seed_bullet_count,
    )
    expand_llm = LLMProvider(
        provider=expand_provider,
        model=expand_model,
        api_key=expand_api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )
    p2_system = PASS2_SYSTEM_TEMPLATE.format(seed_pointers=seed_pointers_text)
    p2_user = PASS2_USER_TEMPLATE.format(title=title, paper_text=paper_text)
    t1 = time.time()
    expand_review_text = expand_llm.complete(
        system=p2_system,
        user=p2_user,
        call_label="sonnet_expand_pass2",
    )
    pass2_elapsed = round(time.time() - t1, 2)
    total_elapsed = round(time.time() - t0, 2)
    logger.info(
        "PASS 2 done: %d chars in %.1fs | total %.1fs",
        len(expand_review_text), pass2_elapsed, total_elapsed,
    )

    # ── Assemble result ───────────────────────────────────────────────────────
    result: dict[str, Any] = {
        "meta": {
            "paper_hash": paper_hash,
            "run_timestamp": run_ts,
            "method": "gpt_seed_sonnet_expand",
            "pass1": {"provider": seed_provider, "model": seed_model},
            "pass2": {"provider": expand_provider, "model": expand_model},
        },
        "pass1_seed_review": {
            "text": seed_review_text,
            "pointers_block": seed_pointers_text,
            "seed_bullet_count": seed_bullet_count,
            "elapsed_sec": pass1_elapsed,
            "char_count": len(seed_review_text),
        },
        "pass2_expansion": {
            "text": expand_review_text,
            "elapsed_sec": pass2_elapsed,
            "char_count": len(expand_review_text),
        },
        "total_elapsed_sec": total_elapsed,
        "title": title,
        "synthesis": _parse_synthesis(expand_review_text),
    }

    seed_slug   = seed_model.replace("/", "_")
    expand_slug = expand_model.replace("/", "_")
    out_path = output_dir / f"{paper_hash}_{seed_slug}_seed_{expand_slug}_expand.json"
    _save_json(result, out_path)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    from compare_experiments import pdf_to_paper_json, resolve_paper_dir

    parser = argparse.ArgumentParser(description="GPT-seeds-Sonnet-expands critic")
    parser.add_argument(
        "paper_dir",
        help="Path to ICLR paper directory (contains abstract.txt + paper.pdf)",
    )
    parser.add_argument("--output-dir",      default="outputs/gpt_seed_sonnet_expand")
    parser.add_argument("--seed-provider",   default=DEFAULT_SEED_PROVIDER)
    parser.add_argument("--seed-model",      default=DEFAULT_SEED_MODEL)
    parser.add_argument("--expand-provider", default=DEFAULT_EXPAND_PROVIDER)
    parser.add_argument("--expand-model",    default=DEFAULT_EXPAND_MODEL)
    parser.add_argument("--max-tokens",      type=int, default=DEFAULT_MAX_TOKENS)
    args = parser.parse_args()

    paper_dir = resolve_paper_dir(args.paper_dir)
    logger.info("Paper dir: %s", paper_dir)

    title = paper_dir.name
    metadata_path = paper_dir / "metadata.json"
    if metadata_path.exists():
        try:
            meta = json.loads(metadata_path.read_text(encoding="utf-8"))
            title = meta.get("title") or title
        except Exception:
            pass

    pdf_path = paper_dir / "paper.pdf"
    if not pdf_path.exists():
        raise FileNotFoundError(f"paper.pdf not found in {paper_dir}")
    paper_json = pdf_to_paper_json(pdf_path, title)
    logger.info("Paper loaded: %d sections", len([k for k in paper_json if k != "_meta"]))

    result = run_gpt_seed_sonnet_expand(
        paper_json=paper_json,
        seed_provider=args.seed_provider,
        seed_model=args.seed_model,
        expand_provider=args.expand_provider,
        expand_model=args.expand_model,
        output_dir=args.output_dir,
        max_tokens=args.max_tokens,
    )

    print("\n" + "═" * 80)
    print(f"PASS 1 — GPT SEED SCAN ({args.seed_model})")
    print("═" * 80)
    print(result["pass1_seed_review"]["text"])
    print("\n" + "═" * 80)
    print(f"PASS 2 — SONNET EXPANSION ({args.expand_model})")
    print("═" * 80)
    print(result["pass2_expansion"]["text"])
    print("\n" + "═" * 80)
    print(f"Seed bullets:   {result['pass1_seed_review']['seed_bullet_count']}")
    print(f"Total elapsed:  {result['total_elapsed_sec']}s")
    print(f"Output saved:   {args.output_dir}/{result['meta']['paper_hash']}_*_expand.json")


if __name__ == "__main__":
    main()
