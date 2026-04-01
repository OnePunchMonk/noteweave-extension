"""
noteweave/backends/
───────────────────
Unified LLM backend abstraction for NoteWeave.

Two modes selected at CLI startup:
  - "opensource"  → all calls go to local Ollama (existing curl-based path)
  - "closesource" → all calls go to OpenAI (gpt-5.4-nano) or Anthropic (claude-sonnet-4-6)

Model assignments (close-source):
  ORCHESTRATOR / routing / ideation / writeup / chat / vlm  →  openai  (gpt-5.4-nano)
  CODING agent (BFTS)                                       →  anthropic (claude-sonnet-4-6)
  EXTRACTOR paragraph condenser / review synthesizer        →  openai  (gpt-5.4-nano)
"""

from .openai_backend import (
    call_openai_chat,
    call_openai_chat_async,
    call_openai_vision,
    get_openai_structured,
    OPENAI_GENERAL_MODEL,
)
from .anthropic_backend import (
    call_anthropic_chat,
    ANTHROPIC_CODING_MODEL,
)

__all__ = [
    "call_openai_chat",
    "call_openai_chat_async",
    "call_openai_vision",
    "get_openai_structured",
    "call_anthropic_chat",
    "OPENAI_GENERAL_MODEL",
    "ANTHROPIC_CODING_MODEL",
]
