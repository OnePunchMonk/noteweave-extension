"""
experiments/single_shot_critic/analyzer_singleshot.py
======================================================
Single-shot analysis runner.

Mirrors the public interface of deep_analysis/analyzer.py so that
compare_experiments.py can call both with identical inputs and get
identically-shaped output dicts.

The only difference from prod:
  - No taxonomy block (saves ~14K input tokens)
  - Output structured as section-by-section commentary instead of
    taxonomy-tagged weakness blocks
  - Model is forced to EXPERIMENT_MODEL (gpt-5.4-mini or whatever you set)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Ensure project root is importable
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parent.parent.parent   # .../Baseline testing/
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ---------------------------------------------------------------------------
# Experiment model — change here to switch both arms simultaneously
# ---------------------------------------------------------------------------
EXPERIMENT_MODEL = "gpt-5.4-mini"
EXPERIMENT_PROVIDER = "openai"
EXPERIMENT_MAX_TOKENS = 20000
DEFAULT_PATTERNS_MARKDOWN = _ROOT / "ICLR_dataset" / "general_review_patterns_from_dump.md"


# ---------------------------------------------------------------------------
# Helpers (duplicated from analyzer.py to keep this file self-contained)
# ---------------------------------------------------------------------------

def _hash_paper(paper_json: dict[str, Any]) -> str:
    serialised = json.dumps(paper_json, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialised.encode()).hexdigest()[:16]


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


def _save_json(data: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    logger.debug("Saved: %s", path)


def _load_patterns_markdown(markdown_path: str | Path | None = None) -> str:
    """Load the shared historical-pattern markdown used by both experiment arms."""
    path = Path(markdown_path) if markdown_path else DEFAULT_PATTERNS_MARKDOWN
    if not path.exists():
        raise FileNotFoundError(f"Patterns markdown not found: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Patterns markdown is empty: {path}")
    return text


# ---------------------------------------------------------------------------
# Parse synthesis fields from raw output text
# ---------------------------------------------------------------------------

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
        "signal_quality":           tier or "see critique",
        "production_viability":     score_line or "see critique",
        "top_hidden_limitation":    sharpest_flaw or "see SHARPEST FLAW section",
        "falsifying_experiment":    "",
        "weakness_sentences":       [],
        "executive_summary":        text[:2000] + ("…" if len(text) > 2000 else ""),
        "recommendation":           tier or "see critique",
        "recommendation_rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def analyze_single_shot(
    paper_json: dict[str, Any],
    api_key: str = "",
    output_dir: str | Path = "outputs",
    model: str = EXPERIMENT_MODEL,
    provider: str = EXPERIMENT_PROVIDER,
    max_tokens: int = EXPERIMENT_MAX_TOKENS,
    patterns_markdown_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Run the single-shot critic experiment on one paper.

    Parameters
    ----------
    paper_json  : dict — same format as deep_analysis.analyze_paper() expects
    api_key     : OpenAI API key (falls back to OPENAI_API_KEY env var)
    output_dir  : where to write *_singleshot.json
    model       : model to use (default: gpt-5.4-mini)
    provider    : provider name (default: openai)
    max_tokens  : output token budget (default: 20000)

    Returns
    -------
    dict  — same top-level schema as analyze_paper():
            {meta, critique, synthesis}
    """
    from single_shot_prompt import build_user_prompt, extract_abstract, SYSTEM_PROMPT
    from resxiv.core.llm_provider import LLMProvider

    paper_hash = _hash_paper(paper_json)
    run_ts = datetime.now(timezone.utc).isoformat()
    title = _extract_title(paper_json)
    output_dir = Path(output_dir)

    logger.info("Single-shot critic: hash=%s | title=%s | model=%s", paper_hash, title[:80], model)

    # Resolve API key
    import os
    if not api_key:
        api_key = os.environ.get("OPENAI_API_KEY", "")
    # Also try deep_analysis/config.yaml as last resort
    if not api_key:
        try:
            import yaml
            cfg_path = _ROOT / "deep_analysis" / "config.yaml"
            with open(cfg_path) as f:
                cfg = yaml.safe_load(f)
            api_key = cfg.get("api_keys", {}).get("openai", "")
        except Exception:
            pass

    # Build paper text
    paper_text = _flatten_paper_json(paper_json)
    abstract = extract_abstract(paper_text)

    # Load shared patterns markdown — same signal both experiment arms get
    logger.info("Loading shared patterns markdown ...")
    taxonomy_block = _load_patterns_markdown(patterns_markdown_path)
    logger.info("Patterns markdown: %d chars", len(taxonomy_block))

    logger.info("Paper text: %d chars | Abstract: %d chars", len(paper_text), len(abstract))

    # Build prompt
    user_prompt = build_user_prompt(
        abstract=abstract,
        full_paper_text=paper_text,
        taxonomy_block=taxonomy_block,
    )
    logger.info("User prompt: %d chars", len(user_prompt))

    # Call LLM
    llm = LLMProvider(
        provider=provider,
        model=model,
        api_key=api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )

    t0 = time.time()
    critique_text = llm.complete(
        system=SYSTEM_PROMPT,
        user=user_prompt,
        call_label="single_shot_critic",
    )
    elapsed = time.time() - t0

    logger.info("Single-shot complete: %d chars in %.1fs", len(critique_text), elapsed)

    # Parse synthesis
    synthesis = _parse_synthesis(critique_text)

    full_result: dict[str, Any] = {
        "meta": {
            "paper_hash":       paper_hash,
            "run_timestamp":    run_ts,
            "provider":         provider,
            "model":            model,
            "inferred_domain":  "auto",
            "inferred_task":    "single_shot_critic",
            "checklist_source": str(Path(patterns_markdown_path).resolve()) if patterns_markdown_path else str(DEFAULT_PATTERNS_MARKDOWN.resolve()),
        },
        "critique": {
            "paper_dir": None,
            "title":     title,
            "metadata":  {},
            "critiques": {
                provider: {
                    "text":         critique_text,
                    "elapsed_sec":  round(elapsed, 2),
                    "char_count":   len(critique_text),
                }
            },
        },
        "synthesis": synthesis,
    }

    # Save
    out_path = output_dir / f"{paper_hash}_singleshot.json"
    _save_json(full_result, out_path)
    logger.info("Saved single-shot output: %s", out_path)

    return full_result
