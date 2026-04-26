"""
experiments/single_shot_critic/enhanced_two_pass.py
====================================================
Enhanced two-pass critic.

PASS 1 — Abstract-only persona generation
  System : lean "you are a domain expert reading only the abstract"
  User   : abstract.txt content → outputs CRITIC PERSONA only:
             • Subfield
             • Core mechanism claimed
             • Critical assumptions
             • Expert checkpoints (what a specialist probes immediately)
             • Known failure modes in this subfield papers often hide

PASS 2 — Full review with Pass-1 persona injected into system message
  System : persona from Pass 1 + "you are now doing the full review"
  User   : full paper text + structured review prompt → outputs:
             • TECHNICAL SUMMARY (implementation details, experimental setup,
                                  datasets, metrics, compute — cite tables/eqs)
             • STRENGTHS / WEAKNESSES
             • FORENSIC DEEP-DIVE (math & logic, eval gaps, confounds)
             • MISSING EVALUATIONS
             • SHARPEST FLAW
             • ACCEPTANCE RECOMMENDATION
             • PRODUCTIONIZABILITY SCORECARD (with evidence column)
             • POINTERS (8-20 atomic bullets, every bullet cites text)

Run with:
  conda run -n resxiv python experiments/single_shot_critic/enhanced_two_pass.py \
      "ICLR_dataset/data/oral/WebDevJudge Evaluating MLLMs as Critiques for Web Development Quality" \
      --output-dir outputs/enhanced_two_pass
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

DEFAULT_MAX_TOKENS = 16000
DEFAULT_MODEL = "gpt-5.4"
DEFAULT_PROVIDER = "openai"

# ─────────────────────────────────────────────────────────────────────────────
# PASS 1 PROMPTS  —  abstract only → persona
# ─────────────────────────────────────────────────────────────────────────────

PASS1_SYSTEM = """\
You are a senior ML/AI researcher building a reviewer persona from an abstract alone.
You have not yet read the full paper.
Your output will be injected into the system prompt of a second-pass full review.
Be precise and domain-specific. Think about what a genuine subfield expert would
suspect, probe, and worry about before reading a single equation.
"""

PASS1_USER_TEMPLATE = """\
Read the abstract below and output ONLY the CRITIC PERSONA block.
Do not review the paper yet. Do not summarize. Just build the persona.

## CRITIC PERSONA
**Subfield:** <1 phrase — e.g. "LLM-as-a-judge for interactive web tasks">
**Core mechanism claimed:** <1 sentence describing what the paper says it does>
**Critical assumptions (3-5):** assumptions the paper must be making for its claims to hold
- <assumption>
**Expert checkpoints — what a domain specialist probes immediately (2-3):**
- <checkpoint: a specific technical question a subfield expert would ask first>
**Known failure modes in this subfield that papers often hide (2-3):**
- <failure mode: a common way papers in this area overclaim or under-validate>

Paper title: {title}

Abstract:
{abstract}
"""

# ─────────────────────────────────────────────────────────────────────────────
# PASS 2 PROMPTS  —  persona in system, full paper in user
# ─────────────────────────────────────────────────────────────────────────────

PASS2_SYSTEM_TEMPLATE = """\
You are a senior ML/AI conference reviewer writing a final structured review.
You are fair, technical, and evidence-driven. You do not praise without citing text.
You do not accept vague motivation as a contribution.
Every flaw you report MUST be backed by a direct reference to a specific claim,
equation, table, section number, or quoted sentence from the paper.

You have already built your reviewer persona from the abstract:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
CRITIC PERSONA (from abstract read)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{persona}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Use this persona throughout. Let it guide where you look for problems.
Actively search beyond the persona checkpoints — the persona is a starting point,
not a complete list. Hunt for mathematical errors, confounds, missing ablations,
scope overclaims, weak baselines, and domain-level issues a generic reviewer misses.
"""

PASS2_USER_TEMPLATE = """\
Write the full structured review of this paper.
Follow every section below in order. Do not skip any section.
Every criticism or finding MUST cite the specific text, table, equation, or section
number that supports it. No freestanding opinions.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## TECHNICAL SUMMARY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Describe the paper's implementation in detail. Cover:
- **Method / Architecture:** exact components, algorithms, key equations (cite eq. numbers)
- **Datasets:** names, sizes, construction pipeline, filtering steps, any LLM involvement
- **Metrics:** what is measured, how aggregated, any thresholding logic
- **Experimental setup:** baselines, ablation structure, compute / hardware if stated
- **Key quantitative results:** specific numbers from tables the paper bases its claims on
Be factual and concrete. ~300-400 words.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## CORE CLAIM
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
One precise, falsifiable sentence stating what the paper claims to show or contribute.
Cite the abstract or introduction directly.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## MAIN RISKS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
The 3-5 most decision-relevant risks that would cause a practitioner to distrust
or not adopt this work. For each risk:
- State the specific threat to the paper's core claim.
- Cite the section, table, or equation where the gap is visible.
- Explain why it is decision-relevant (what fails in practice if this risk materialises).

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## DOMAIN-SPECIFIC CONCERNS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Issues a specialist in this subfield would immediately raise but a generic reviewer
would miss. Cover:
- Assumptions that break in the real deployment setting of this method.
- Known failure modes in this subfield that the paper does not address.
- Domain-specific evaluation gaps (wrong benchmarks, wrong metrics, wrong data regime).
- Implicit constraints on data, compute, or infrastructure the paper glosses over.
Each point must cite specific paper evidence.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## STRENGTHS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Genuine strengths only. Each bullet must cite the specific section or result.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## WEAKNESSES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
All weaknesses with evidence. Cover: claims, methodology, evaluation design, scope.
Each bullet cites a specific location in the paper.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## FORENSIC DEEP-DIVE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Go deep on the highest-risk issues your persona flagged AND any new ones found.
For each issue:
1. State the issue precisely.
2. Quote or cite the specific text / equation / table.
3. Explain what it breaks and why it matters to the paper's core claim.
Use sub-sections freely: ### Math & Logic Errors | ### Eval Gaps | ### Confounds | ### Scope

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## MISSING EVALUATIONS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
For each missing eval: what experiment is absent, which specific claim it would
validate or refute, and why the omission is decision-relevant.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## SHARPEST FLAW
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
One paragraph. The single issue that most undermines the paper's core claim.
Must include a direct reference to the paper.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## ACCEPTANCE RECOMMENDATION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Score:** X/10
**Decision:** Accept / Borderline / Reject / Strong Reject
**Tier prediction:** oral / accepted / conditional / rejected
**Reasoning:** <1 sentence citing specific evidence from the paper>

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## DATASET & DEPLOYMENT AUDIT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Examine the paper's datasets and deployment story with fresh eyes. Do not assume
any prior knowledge of what issues exist — find them yourself from the paper text.

For DATASETS, identify any of the following that actually apply (only cite what
you can find evidence for in the paper — do not fabricate):
- Construction bias: how were examples collected, filtered, or labeled? Who did it?
  Could selection artifacts explain the results?
- Scale/distribution mismatch: is the evaluation distribution representative of
  real-world use? Are there coverage gaps?
- Label quality: how were ground-truth labels obtained? What is the noise model?
- Data leakage or contamination: could any test data have been seen during training
  or benchmark construction?
- License / sourcing concerns: are the datasets publicly available and unrestricted?
- Synthetic vs real: are any datasets synthetically generated or LLM-annotated?
  If so, what circularity risks does this introduce?

For DEPLOYMENT / PRODUCTIONIZATION, identify any of the following that actually apply:
- Inference-time requirements that differ from training (e.g., extra inputs, models,
  or variables available at training but not at inference)
- Infrastructure assumptions (compute, memory, API dependencies, special hardware)
  that are not discussed but are required by the method
- Latency or throughput concerns for real-time use
- Versioning / drift sensitivity: does the method depend on specific model versions
  or data snapshots that will go stale?
- Integration complexity: how many components must be wired together? Are any
  proprietary or non-open?
- Failure modes under distribution shift that a production system would encounter

Cite every issue with the specific section, table, or sentence from the paper.
If a concern does not apply, do not mention it.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## PRODUCTIONIZABILITY SCORECARD
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
| Dimension                   | Score 1-5 | Evidence from paper                  |
|-----------------------------|-----------|--------------------------------------|
| Reproducibility             |           |                                      |
| Data availability           |           |                                      |
| Compute accessibility       |           |                                      |
| Implementation completeness |           |                                      |
| Generalization evidence     |           |                                      |
| Claim-to-evidence ratio     |           |                                      |
| Statistical rigour          |           |                                      |

Overall productionizability: X/5

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
## POINTERS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Rules:
- 8-20 bullets.
- Each bullet = exactly one concrete criticism or risk.
- Every bullet MUST cite the specific text, table, equation, or section supporting it.
- No praise. No merged issues.
- Prefer domain-specific and decision-relevant over generic.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{patterns_block}Paper title: {title}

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
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    key = os.environ.get(env_map.get(provider, ""), "")
    if key:
        return key
    try:
        cfg = yaml.safe_load((_ROOT / "deep_analysis" / "config.yaml").read_text())
        return cfg.get("api_keys", {}).get(provider, "")
    except Exception:
        return ""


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

def run_enhanced_two_pass(
    paper_json: dict[str, Any],
    abstract: str,
    provider: str = DEFAULT_PROVIDER,
    model: str = DEFAULT_MODEL,
    output_dir: str | Path = "outputs/enhanced_two_pass",
    max_tokens: int = DEFAULT_MAX_TOKENS,
    patterns_markdown_path: str | Path | None = None,
    persona_override: str | None = None,
    pass2_on_chunk=None,
) -> dict[str, Any]:
    from services.llm.llm_provider import LLMProvider

    import hashlib

    serialised = json.dumps(paper_json, sort_keys=True, ensure_ascii=False)
    paper_hash = hashlib.sha256(serialised.encode()).hexdigest()[:16]

    title = _extract_title(paper_json)
    paper_text = _flatten_paper_json(paper_json)
    output_dir = Path(output_dir)
    api_key = _load_api_key(provider)
    run_ts = datetime.now(timezone.utc).isoformat()

    llm = LLMProvider(
        provider=provider,
        model=model,
        api_key=api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )

    # ── PASS 1: abstract only → persona ──────────────────────────────────────
    # If caller provided a domain-specific persona, skip Pass 1 entirely.
    # Saves one LLM call; keeps tone consistent across papers in the same pill.
    t0 = time.time()
    if persona_override and persona_override.strip():
        persona_text = persona_override.strip()
        pass1_elapsed = 0.0
        logger.info("PASS 1 skipped — using persona_override (%d chars)", len(persona_text))
    else:
        logger.info("PASS 1 (abstract → persona) | hash=%s | model=%s/%s", paper_hash, provider, model)
        p1_user = PASS1_USER_TEMPLATE.format(title=title, abstract=abstract)
        persona_text = llm.complete(
            system=PASS1_SYSTEM,
            user=p1_user,
            call_label="enhanced_two_pass_p1",
        )
        pass1_elapsed = round(time.time() - t0, 2)
        logger.info("PASS 1 done: %d chars in %.1fs", len(persona_text), pass1_elapsed)

    # ── PASS 2: persona in system + full paper in user ────────────────────────
    logger.info("PASS 2 (full paper review) starting ...")
    p2_system = PASS2_SYSTEM_TEMPLATE.format(persona=persona_text)

    # Optionally inject patterns markdown as a calibration block
    if patterns_markdown_path:
        patterns_text = Path(patterns_markdown_path).read_text(encoding="utf-8").strip()
        patterns_block = (
            "HISTORICAL REVIEW PATTERNS (calibration only — not exhaustive):\n"
            "Use these as a cross-paper signal for common rejection patterns, "
            "novelty bar, and scope issues. Do NOT treat them as a checklist; "
            "actively search beyond them for paper-specific flaws.\n\n"
            f"{patterns_text}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        logger.info("Patterns markdown injected: %d chars", len(patterns_text))
    else:
        patterns_block = ""

    p2_user = PASS2_USER_TEMPLATE.format(title=title, paper_text=paper_text, patterns_block=patterns_block)
    t1 = time.time()
    # Pass 2 is the longest single LLM wait in the pipeline. Stream it when
    # the caller passes a callback — the webview gets the review materialize
    # live rather than a 15-20s blank wait.
    if pass2_on_chunk is not None and callable(pass2_on_chunk):
        review_text = llm.complete_stream(
            system=p2_system,
            user=p2_user,
            on_chunk=pass2_on_chunk,
            call_label="enhanced_two_pass_p2",
        )
    else:
        review_text = llm.complete(
            system=p2_system,
            user=p2_user,
            call_label="enhanced_two_pass_p2",
        )
    pass2_elapsed = round(time.time() - t1, 2)
    total_elapsed = round(time.time() - t0, 2)
    logger.info("PASS 2 done: %d chars in %.1fs | total %.1fs", len(review_text), pass2_elapsed, total_elapsed)

    # ── Assemble result ──────────────────────────────────────────────────────
    result: dict[str, Any] = {
        "meta": {
            "paper_hash": paper_hash,
            "run_timestamp": run_ts,
            "provider": provider,
            "model": model,
            "method": "enhanced_two_pass",
            "patterns_markdown": str(patterns_markdown_path) if patterns_markdown_path else None,
        },
        "pass1_persona": {
            "text": persona_text,
            "elapsed_sec": pass1_elapsed,
            "char_count": len(persona_text),
        },
        "pass2_review": {
            "text": review_text,
            "elapsed_sec": pass2_elapsed,
            "char_count": len(review_text),
        },
        "total_elapsed_sec": total_elapsed,
        "title": title,
        "synthesis": _parse_synthesis(review_text),
    }

    slug = model.replace("/", "_")
    variant = "enhanced_two_pass_with_patterns" if patterns_markdown_path else "enhanced_two_pass"
    out_path = output_dir / f"{paper_hash}_{provider}_{slug}_{variant}.json"
    _save_json(result, out_path)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    from compare_experiments import pdf_to_paper_json, resolve_paper_dir

    parser = argparse.ArgumentParser(description="Enhanced two-pass critic")
    parser.add_argument("paper_dir", help="Path to ICLR paper directory (contains abstract.txt + paper.pdf)")
    parser.add_argument("--output-dir", default="outputs/enhanced_two_pass")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument(
        "--patterns-markdown",
        default=None,
        help="Path to patterns markdown file to inject into Pass 2 (optional)",
    )
    args = parser.parse_args()

    paper_dir = resolve_paper_dir(args.paper_dir)
    logger.info("Paper dir: %s", paper_dir)

    # Read abstract.txt — Pass 1 input
    abstract_path = paper_dir / "abstract.txt"
    if not abstract_path.exists():
        raise FileNotFoundError(f"abstract.txt not found in {paper_dir}")
    abstract = abstract_path.read_text(encoding="utf-8").strip()
    logger.info("Abstract loaded: %d chars", len(abstract))

    # Read title from metadata.json if available, else use folder name
    title = paper_dir.name
    metadata_path = paper_dir / "metadata.json"
    if metadata_path.exists():
        try:
            meta = json.loads(metadata_path.read_text(encoding="utf-8"))
            title = meta.get("title") or title
        except Exception:
            pass

    # Parse full paper PDF — Pass 2 input
    pdf_path = paper_dir / "paper.pdf"
    if not pdf_path.exists():
        raise FileNotFoundError(f"paper.pdf not found in {paper_dir}")
    paper_json = pdf_to_paper_json(pdf_path, title)
    logger.info("Paper loaded: %d sections", len([k for k in paper_json if k != "_meta"]))

    result = run_enhanced_two_pass(
        paper_json=paper_json,
        abstract=abstract,
        provider=args.provider,
        model=args.model,
        output_dir=args.output_dir,
        max_tokens=args.max_tokens,
        patterns_markdown_path=args.patterns_markdown,
    )

    # Print both passes to terminal
    print("\n" + "═" * 80)
    print("PASS 1 — CRITIC PERSONA (from abstract)")
    print("═" * 80)
    print(result["pass1_persona"]["text"])
    print("\n" + "═" * 80)
    print("PASS 2 — FULL REVIEW")
    print("═" * 80)
    print(result["pass2_review"]["text"])
    print("\n" + "═" * 80)
    print(f"Total elapsed:  {result['total_elapsed_sec']}s")
    print(f"Output saved:   {args.output_dir}/{result['meta']['paper_hash']}_*_enhanced_two_pass.json")


if __name__ == "__main__":
    main()
