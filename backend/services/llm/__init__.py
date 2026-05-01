"""
core — Foundation layer for the ResXiv analysis pipeline.

Provides:
    - Unified configuration (config.py)
    - Provider-agnostic LLM client (llm_provider.py)
    - UUID-based run storage (storage.py)
    - Shared data models (models.py)

All other modules import from core — never read config files directly.
"""

from .config import load_config, AppConfig
from .llm_provider import (
    LLMProvider,
    set_usage_context,
    clear_usage_context,
    record_llm_usage,
)
from .storage import RunStorage

__all__ = [
    "load_config", "AppConfig", "LLMProvider", "RunStorage",
    "set_usage_context", "clear_usage_context", "record_llm_usage",
]
