"""
noteweave/backends/anthropic_backend.py
────────────────────────────────────────
Anthropic backend for Noteweave close-source mode.

Used exclusively for:
  - BFTS coding agent  (claude-sonnet-4-6)

Note: The treesearch backend already has backend_anthropic.py (Bedrock).
This backend uses the direct Anthropic API (ANTHROPIC_API_KEY) instead.
"""

import os
import sys
import time
from typing import Any

try:
    import anthropic
except ImportError:
    raise ImportError("anthropic package not installed. Run: pip install anthropic")

# ── Model names ────────────────────────────────────────────────────────────────
ANTHROPIC_CODING_MODEL = "claude-sonnet-4-6"  # BFTS coding agent

# ── Client (lazy singleton) ────────────────────────────────────────────────────
_client: "anthropic.Anthropic | None" = None


def _get_client() -> "anthropic.Anthropic":
    global _client
    if _client is None:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise EnvironmentError("ANTHROPIC_API_KEY env var is not set.")
        _client = anthropic.Anthropic(api_key=api_key)
    return _client


# ── Chat ───────────────────────────────────────────────────────────────────────

def call_anthropic_chat(
    messages: list[dict],
    system_message: str = "",
    model: str = ANTHROPIC_CODING_MODEL,
    max_tokens: int = 12000,
    stream: bool = False,
) -> str:
    """
    Sync Anthropic chat call. Returns full content string.

    Note: Anthropic's temperature for claude-sonnet-4-6 is fixed at 1 by default
    (extended thinking requires budget_tokens; standard calls can set temperature).
    We keep temperature at 1 for the coding model to match qwen3-coder:temp=1.0.

    If stream=True, writes tokens to stderr for CLI live display.
    """
    client = _get_client()

    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if system_message:
        kwargs["system"] = system_message

    if stream:
        with client.messages.stream(**kwargs) as s:
            full = ""
            for text in s.text_stream:
                full += text
                sys.stderr.write(text)
                sys.stderr.flush()
        sys.stderr.write("\n")
        sys.stderr.flush()
        return full
    else:
        response = client.messages.create(**kwargs)
        return response.content[0].text if response.content else ""


def call_anthropic_chat_with_retry(
    messages: list[dict],
    system_message: str = "",
    model: str = ANTHROPIC_CODING_MODEL,
    max_tokens: int = 12000,
    stream: bool = False,
    max_retries: int = 3,
) -> str:
    """Anthropic chat with exponential backoff retry on rate limit / API errors."""
    RETRY_EXCEPTIONS = (
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        anthropic.APITimeoutError,
        anthropic.InternalServerError,
    )
    for attempt in range(max_retries):
        try:
            return call_anthropic_chat(
                messages=messages,
                system_message=system_message,
                model=model,
                max_tokens=max_tokens,
                stream=stream,
            )
        except RETRY_EXCEPTIONS as e:
            wait = 2 ** attempt
            print(f"[anthropic] API error (attempt {attempt+1}/{max_retries}): {e}. Retrying in {wait}s ...")
            time.sleep(wait)
        except Exception as e:
            print(f"[anthropic] Non-retryable error: {e}")
            raise
    raise RuntimeError(f"[anthropic] All {max_retries} retries failed.")
