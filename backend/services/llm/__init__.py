"""
services/llm — Unified LLM client + per-session usage logging.

Public exports:
    LLM                    — the single LLM client class (provider-agnostic)
    ToolStreamResult       — return type for LLM.stream_with_tools
    set_usage_context      — activate per-call JSONL logging for a pipeline run
    clear_usage_context    — deactivate logging
    record_llm_usage       — write one usage record (called from LLM internals)
    load_config / AppConfig / RunStorage — legacy config + run storage helpers
"""

from .client import LLM, ToolStreamResult
from .config import load_config, AppConfig
from .storage import RunStorage
from .usage import (
    clear_usage_context,
    record_llm_usage,
    set_usage_context,
    set_user_context,
)

__all__ = [
    "LLM", "ToolStreamResult",
    "load_config", "AppConfig", "RunStorage",
    "set_usage_context", "clear_usage_context", "record_llm_usage",
    "set_user_context",
]
