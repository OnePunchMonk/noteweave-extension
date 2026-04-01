"""
openai_client.py - Async OpenAI client for extractor module with prompt caching support.

Uses AsyncOpenAI for concurrency. OpenAI automatically caches prompt prefixes
(>1024 tokens) for identical system prompts, reducing latency and cost on
repeated calls with the same system prompt (e.g., paragraph condensation).
"""

from openai import AsyncOpenAI, OpenAI
import os

# Async client singleton
_async_client: AsyncOpenAI | None = None
# Sync client singleton (for backward compat)
_sync_client: OpenAI | None = None

DEFAULT_MODEL = "gpt-5.4-nano"  # general purpose: routing, ideation, writeup, extractor, vision
MAX_COMPLETION_TOKENS = 16_000  # gpt-5.4-nano supports up to 128k but extractor needs ~2-4k max


def _get_api_key() -> str:
    """Lazy API key read so _load_dotenv() in CLI runs first."""
    key = os.getenv("OPENAI_API_KEY", "")
    if not key:
        raise EnvironmentError("OPENAI_API_KEY env var is not set.")
    return key


def get_async_client() -> AsyncOpenAI:
    """Get or create async OpenAI client instance."""
    global _async_client
    if _async_client is None:
        _async_client = AsyncOpenAI(api_key=_get_api_key())
    return _async_client


def get_openai_client() -> OpenAI:
    """Get or create sync OpenAI client instance (backward compat)."""
    global _sync_client
    if _sync_client is None:
        _sync_client = OpenAI(api_key=_get_api_key())
    return _sync_client


async def call_openai_chat_async(
    messages: list[dict],
    model: str = DEFAULT_MODEL,
    max_completion_tokens: int = MAX_COMPLETION_TOKENS,
) -> str | None:
    """
    Async OpenAI chat call.

    OpenAI automatically applies prompt caching for prompts >1024 tokens
    when the prefix (system prompt) is identical across calls. This means
    repeated paragraph condensation calls with the same system prompt
    get cached_tokens discounts automatically.

    Note: gpt-5-mini only supports default temperature (1) — not passed.
    """
    try:
        client = get_async_client()
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            max_completion_tokens=min(max_completion_tokens, MAX_COMPLETION_TOKENS),
            stream=False,
        )
        usage = response.usage
        if usage and hasattr(usage, "prompt_tokens_details"):
            details = usage.prompt_tokens_details
            if details and hasattr(details, "cached_tokens"):
                cached = details.cached_tokens
                if cached and cached > 0:
                    print(f"  [cache] {cached}/{usage.prompt_tokens} prompt tokens cached")
        return response.choices[0].message.content
    except Exception as e:
        print(f"OpenAI API error: {e}")
        return None


def call_openai_chat(
    messages: list[dict],
    model: str = DEFAULT_MODEL,
    max_completion_tokens: int = MAX_COMPLETION_TOKENS,
) -> str | None:
    """Sync wrapper for backward compatibility."""
    try:
        client = get_openai_client()
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            max_completion_tokens=min(max_completion_tokens, MAX_COMPLETION_TOKENS),
            stream=False,
        )
        return response.choices[0].message.content
    except Exception as e:
        print(f"OpenAI API error: {e}")
        return None
