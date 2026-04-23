"""
deep_analysis/analyzer.py
==========================
Core analysis orchestration — powered by the E3 enhanced two-pass critic.

``analyze_paper(paper_json, ...)`` is the single public entry point.
It flattens the {section: text} paper JSON into raw text, then runs the
enhanced two-pass critique via
``experiments.single_shot_critic.enhanced_two_pass.run_enhanced_two_pass()``.

Now uses the unified core.config and core.llm_provider.
Outputs markdown by default (configurable).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Ensure project root is importable regardless of working directory
# ---------------------------------------------------------------------------
_BASELINE = Path(__file__).resolve().parent.parent   # .../Baseline testing/
if str(_BASELINE) not in sys.path:
    sys.path.insert(0, str(_BASELINE))

from experiments.single_shot_critic.enhanced_two_pass import (  # noqa: E402
    run_enhanced_two_pass,
    _extract_title,
    _flatten_paper_json,
    _parse_synthesis,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config loader — tries core.config, falls back to deep_analysis/config.yaml
# ---------------------------------------------------------------------------

def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load config. Tries unified core.config first, then deep_analysis/config.yaml."""
    # Try unified config
    if config_path is None:
        try:
            from services.llm.config import load_config as _load_core
            app = _load_core()
            return {
                "providers": [app.analysis.llm.provider],
                "primary_model": app.analysis.llm.model,
                "output": {
                    "output_dir": app.analysis.output_dir,
                    "save_intermediate": app.analysis.save_intermediate,
                    "format": app.analysis.output_format,
                },
            }
        except Exception:
            pass

    # Fall back to YAML
    if config_path is None:
        config_path = Path(__file__).parent / "config.yaml"
    with open(config_path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _save_intermediate(
    data: dict[str, Any],
    label: str,
    output_dir: Path,
    paper_hash: str,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = output_dir / f"{paper_hash}_{label}.json"
    with open(filename, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    logger.debug("Intermediate output saved: %s", filename)


def _hash_paper(paper_json: dict[str, Any]) -> str:
    serialised = json.dumps(paper_json, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialised.encode()).hexdigest()[:16]




def _resolve_provider_and_model(config: dict[str, Any]) -> tuple[str, str]:
    """
    Determine provider and model from config.
    Falls back to ("openai", "gpt-5.4").
    """
    provider = config.get("provider", None)
    if not provider:
        providers = config.get("providers", [])
        provider = providers[0] if providers else "openai"
    models_cfg = config.get("models", {})
    model = models_cfg.get(provider, {}).get("model", None)
    if not model:
        model = config.get("primary_model", "gpt-5.4")
    return provider, model


# ---------------------------------------------------------------------------
# Main analysis entry point
# ---------------------------------------------------------------------------

def analyze_paper(
    paper_json: dict[str, Any],
    config: dict[str, Any] | None = None,
    domain: str = "auto",          # kept for API compat — used only for metadata
    config_path: str | Path | None = None,
    prompts_path: str | Path | None = None,  # kept for API compat — unused
    persona_override: str | None = None,
    pass2_on_chunk=None,
) -> dict[str, Any]:
    """
    Run the E3 enhanced two-pass critique on a paper.

    Drop-in replacement for the old taxonomy critic.  The public API is
    identical so ``orchestrator.py``, ``main.py``, and ``__init__.py`` need
    no changes.

    Parameters
    ----------
    paper_json  : dict
        The {section_name: section_text, "_meta": {...}} dict from docling.
    config      : dict, optional
        Pre-loaded config dict. If None, loaded from config.yaml.
    domain      : str
        Ignored — retained for API compatibility.
    config_path : path, optional
        Override path to config.yaml.
    prompts_path: path, optional
        Ignored — retained for API compatibility.

    Returns
    -------
    dict
        Keys:
        - ``meta``      : run metadata (hash, timestamp, model, provider…)
        - ``critique``  : E3 two-pass output (pass1_persona + pass2_review)
        - ``synthesis`` : summary block readable by ``orchestrator.py`` /
                          ``main.py`` (signal_quality, production_viability,
                          recommendation, top_hidden_limitation,
                          executive_summary, …)
    """
    if config is None:
        config = load_config(config_path)

    paper_hash = _hash_paper(paper_json)
    run_ts = datetime.now(timezone.utc).isoformat()
    title = _extract_title(paper_json)

    output_dir = Path(config.get("output", {}).get("output_dir", "outputs"))
    save_intermediate: bool = config.get("output", {}).get("save_intermediate", True)

    provider, model = _resolve_provider_and_model(config)
    max_tokens: int = (
        config.get("models", {}).get(provider, {}).get("max_tokens", 16000)
    )

    logger.info(
        "Starting E3 enhanced two-pass critique. Hash: %s | Title: %s | %s/%s",
        paper_hash, title[:80], provider, model,
    )

    # ------------------------------------------------------------------
    # Extract abstract from paper_json for Pass 1
    # ------------------------------------------------------------------
    abstract: str = ""
    for key in ("abstract", "Abstract", "ABSTRACT"):
        if key in paper_json and isinstance(paper_json[key], str):
            abstract = paper_json[key].strip()
            break
    if not abstract:
        # Fall back: first non-_meta section
        for key, val in paper_json.items():
            if key != "_meta" and isinstance(val, str) and val.strip():
                abstract = val.strip()[:2000]
                break
    logger.info("Abstract: %d chars", len(abstract))

    # ------------------------------------------------------------------
    # Run E3 enhanced two-pass critique
    # ------------------------------------------------------------------
    e3_result = run_enhanced_two_pass(
        paper_json=paper_json,
        abstract=abstract,
        provider=provider,
        model=model,
        output_dir=output_dir / "json_cache",
        max_tokens=max_tokens,
        persona_override=persona_override,
        pass2_on_chunk=pass2_on_chunk,
    )

    if save_intermediate:
        _save_intermediate(e3_result, "e3_two_pass", output_dir, paper_hash)

    # ------------------------------------------------------------------
    # Build synthesis from the Pass 2 review text (same fields as before
    # so orchestrator.py / main.py need no changes).
    # ------------------------------------------------------------------
    review_text: str = e3_result.get("pass2_review", {}).get("text", "")
    synthesis: dict[str, Any] = _parse_synthesis(review_text)

    # ------------------------------------------------------------------
    # Assemble full result
    # ------------------------------------------------------------------
    full_result: dict[str, Any] = {
        "meta": {
            "paper_hash":        paper_hash,
            "run_timestamp":     run_ts,
            "provider":          provider,
            "model":             model,
            "inferred_domain":   domain,
            "inferred_task":     "enhanced_two_pass",
            "method":            "E3",
        },
        "critique":  e3_result,
        "synthesis": synthesis,
    }

    if save_intermediate:
        _save_intermediate(full_result, "full_analysis", output_dir, paper_hash)

    logger.info(
        "E3 two-pass complete. Tier: %s | Score: %s | Elapsed: %.1fs",
        synthesis.get("signal_quality", "?"),
        synthesis.get("production_viability", "?"),
        e3_result.get("total_elapsed_sec", 0),
    )

    return full_result
