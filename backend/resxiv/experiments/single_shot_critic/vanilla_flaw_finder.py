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

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

DEFAULT_MAX_TOKENS = 16000

SYSTEM_PROMPT = """You are a rigorous ML/AI research reviewer with deep subfield expertise. \
You are fair, technical, and evidence-driven. \
Your task is simple: find the most important flaws, risks, unsupported claims, missing validations, and domain-level issues in the paper. \
Do not be hostile for the sake of it. \
Do not assume generic benchmark criticisms are sufficient; actively consider domain-specific concerns that a specialist would raise. \
Support your points with concrete evidence from the paper when possible."""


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


def build_vanilla_prompt(title: str, paper_text: str) -> str:
    return f"""Review this ML/AI paper with one goal: find the most decision-relevant flaws.

Important instructions:
- Be fair, technical, and domain-aware.
- Look for domain-specific issues that a generic reviewer might miss.
- Focus on unsupported claims, hidden assumptions, weak baselines, edge cases, confounds, missing validations, and incorrect or overstated statements.
- Do not use any historical review notes or external checklists.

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


def analyze_vanilla(
    paper_json: dict[str, Any],
    api_key: str = "",
    output_dir: str | Path = "outputs",
    model: str = "gpt-5.4",
    provider: str = "openai",
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    from resxiv.core.llm_provider import LLMProvider

    import os
    import yaml

    if not api_key:
        env_map = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "gemini": "GEMINI_API_KEY",
        }
        env_name = env_map.get(provider, "")
        if env_name:
            api_key = os.environ.get(env_name, "")
    if not api_key:
        try:
            cfg = yaml.safe_load((_ROOT / "deep_analysis" / "config.yaml").read_text())
            api_key = cfg.get("api_keys", {}).get(provider, "")
        except Exception:
            pass

    paper_hash = _hash_paper(paper_json)
    run_ts = datetime.now(timezone.utc).isoformat()
    title = _extract_title(paper_json)
    paper_text = _flatten_paper_json(paper_json)
    output_dir = Path(output_dir)

    prompt = build_vanilla_prompt(title, paper_text)
    llm = LLMProvider(
        provider=provider,
        model=model,
        api_key=api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )

    started = time.time()
    critique_text = llm.complete(
        system=SYSTEM_PROMPT,
        user=prompt,
        call_label="vanilla_flaw_finder",
    )
    elapsed = round(time.time() - started, 2)

    full_result: dict[str, Any] = {
        "meta": {
            "paper_hash": paper_hash,
            "run_timestamp": run_ts,
            "provider": provider,
            "model": model,
            "inferred_domain": "auto",
            "inferred_task": "vanilla_flaw_finder",
            "checklist_source": "none",
        },
        "critique": {
            "paper_dir": None,
            "title": title,
            "metadata": {},
            "critiques": {
                provider: {
                    "text": critique_text,
                    "elapsed_sec": elapsed,
                    "char_count": len(critique_text),
                }
            },
        },
        "synthesis": _parse_synthesis(critique_text),
    }

    out_path = output_dir / f"{paper_hash}_{provider}_{model.replace('/', '_')}_vanilla.json"
    _save_json(full_result, out_path)
    return full_result