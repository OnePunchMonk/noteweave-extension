"""
services/llm/usage.py — Per-session LLM usage logging.

Extracted from the old llm_provider.py during the LLM-client consolidation.
Every LLM call site (the unified LLM class, the few remaining direct SDK
sites) writes one JSONL line per call here so cost analysis and per-session
billing have a unified trail.

Usage:
    from services.llm import set_usage_context, record_llm_usage

    # Set once per pipeline run (e.g. pipeline_job entrypoint):
    set_usage_context(session_id="abc123", runs_dir=Path("runs"))

    # Then every record_llm_usage(...) call appends to
    # runs/abc123/llm_usage.jsonl. No-op outside the activated context
    # (CLI scripts, test runners, etc.).
"""
from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_usage_ctx: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "_usage_ctx", default=None,
)


def set_usage_context(session_id: str, runs_dir: Path) -> None:
    """Activate per-call token logging for the current async/thread context."""
    _usage_ctx.set({"session_id": session_id, "runs_dir": Path(runs_dir)})


def clear_usage_context() -> None:
    """Deactivate token logging."""
    _usage_ctx.set(None)


def record_llm_usage(
    *,
    provider: str,
    model: str,
    label: str,
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    total_tokens: Optional[int],
    elapsed_s: float,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Write one record to runs/<session_id>/llm_usage.jsonl if usage context
    is set; no-op otherwise.

    Module-level so any call site (LLM class, leftover direct-SDK code) can
    record usage without instantiating a provider.
    """
    ctx = _usage_ctx.get()
    if not ctx:
        return
    record: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": ctx["session_id"],
        "provider": provider,
        "model": model,
        "label": label or "unlabelled",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "elapsed_s": elapsed_s,
    }
    if extra:
        for k, v in extra.items():
            record.setdefault(k, v)
    try:
        log_path = ctx["runs_dir"] / ctx["session_id"] / "llm_usage.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:
        logger.warning("Failed to write llm_usage.jsonl: %s", e)
