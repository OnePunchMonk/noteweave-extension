"""
utils/llm_utils.py — Async LLM helpers for the Noteweave backend.

Keys are read from os.environ (loaded from .env at startup via config.py).
"""
from __future__ import annotations

import asyncio
import os
from typing import Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# ── Model config ───────────────────────────────────────────────────────────────
GENERAL_MODEL = "gpt-5.4"
CODING_MODEL  = "claude-sonnet-4-6"
# Smallest/cheapest OpenAI model — used for one-shot tasks like history
# compaction summaries. gpt-5-nano is the right pick: very cheap, fast,
# and the summary task is bounded (a few hundred words of prose). Override
# with NW_SUMMARIZER_MODEL env var only if you want a different one.
SUMMARIZER_MODEL = os.environ.get("NW_SUMMARIZER_MODEL", "gpt-5-nano")

# Per-model input-context windows. The meter denominator picks the entry
# matching the agent's current model. Add new models here as we adopt them.
# Source: provider docs as of model release. Values are conservative —
# we leave headroom for output tokens (which compete for the same budget
# in some providers) by using the official "input context" number, not
# input+output max.
MODEL_CONTEXT_LIMITS: dict[str, int] = {
    # OpenAI gpt-5 family. Numbers are the *standard-pricing* working budget,
    # not the documented theoretical max. OpenAI advertises 400K on gpt-5/5.5
    # but enforces a 272K input cap in production — past that you pay a 2x
    # input/1.5x output premium for the rest of the session, so 272K is the
    # right denominator for triggering compaction. Source: OpenAI community
    # thread + GPT-5.5 model card (April 2026).
    "gpt-5.5":      272_000,
    "gpt-5.4":      272_000,
    "gpt-5":        272_000,
    "gpt-5-mini":   272_000,
    "gpt-5-nano":   272_000,
    # Anthropic Claude 4.x. Sonnet 4.6 / Opus 4.7 ship the full 1M at
    # standard pricing. Haiku 4.5 stays at 200K. Source: platform.claude.com
    # context-windows doc (April 2026).
    "claude-sonnet-4-6":   1_000_000,
    "claude-opus-4-7":     1_000_000,
    "claude-haiku-4-5":      200_000,
    "claude-haiku-4-5-20251001": 200_000,
}
# Fallback when we encounter an unfamiliar model id.
DEFAULT_CONTEXT_LIMIT = int(os.environ.get("NW_CONTEXT_WINDOW", "200000"))

# ── Effective-context ceiling (the number that drives compaction) ──────────
#
# The advertised window (e.g. 1M tokens for Sonnet 4.6) is NOT the right
# denominator for "is the prompt getting too big to reason over". Long-context
# benchmarks (Lost-in-the-Middle, RULER, NoLiMa, Chroma "Context Rot") all
# show that real reasoning quality drops well before the advertised max:
#
#   - Claude Sonnet 4.x — useful reasoning to ~150-200K, even at 1M ceiling
#   - GPT-5 family       — useful to ~120-160K despite 272K standard cap
#   - Haiku 4.5          — useful to ~100K of its 200K window
#
# So we track TWO numbers per model:
#   - context_limit_for_model(model)       → real API-enforced max (for safety)
#   - effective_context_limit_for_model(m) → reasoning-quality ceiling (for UI / compaction)
#
# The meter, the user "compact now?" prompt, and the auto-compact trigger
# all use the EFFECTIVE number. The actual API call is still bounded by
# the real limit. This keeps us out of the lost-in-the-middle zone where
# instruction-following degrades and hallucinations creep in.
EFFECTIVE_CONTEXT_LIMITS: dict[str, int] = {
    # OpenAI: research suggests reliable to ~120-160K; pick 140K as the
    # conservative "above this, expect drift" line. Mini/nano are smaller
    # models and degrade earlier in proportion — use 100K.
    "gpt-5.5":     140_000,
    "gpt-5.4":     140_000,
    "gpt-5":       140_000,
    "gpt-5-mini":  100_000,
    "gpt-5-nano":  100_000,
    # Anthropic: Sonnet/Opus 4.x stay coherent further than GPT-5 in
    # community testing (Anthropic also published better RULER results),
    # but past 200K reasoning quality still drops noticeably. Pick 180K.
    "claude-sonnet-4-6":         180_000,
    "claude-opus-4-7":           180_000,
    "claude-haiku-4-5":          100_000,
    "claude-haiku-4-5-20251001": 100_000,
}
# Override-able via env if a future model needs different tuning without code change.
DEFAULT_EFFECTIVE_CONTEXT_LIMIT = int(
    os.environ.get("NW_EFFECTIVE_CONTEXT_WINDOW", "150000")
)

# Compaction triggers when running input usage crosses this fraction OF THE
# EFFECTIVE LIMIT (not the advertised max). 0.60 puts us at ~108K for Sonnet
# and ~84K for GPT-5 — comfortably inside the "still reasoning well" band.
COMPACT_AT_FRACTION = float(os.environ.get("NW_COMPACT_AT", "0.60"))


def context_limit_for_model(model: str) -> int:
    """Return the API-enforced input-context window (in tokens) for a given
    model id. Used for safety/headroom — NOT for compaction decisions.

    Tries exact match first, then prefix match (so 'claude-sonnet-4-6-…'
    falls back to 'claude-sonnet-4-6'). Falls back to DEFAULT_CONTEXT_LIMIT
    for unknown ids.
    """
    if not model:
        return DEFAULT_CONTEXT_LIMIT
    if model in MODEL_CONTEXT_LIMITS:
        return MODEL_CONTEXT_LIMITS[model]
    for known, limit in MODEL_CONTEXT_LIMITS.items():
        if model.startswith(known):
            return limit
    return DEFAULT_CONTEXT_LIMIT


def effective_context_limit_for_model(model: str) -> int:
    """Return the reasoning-quality ceiling for a model id.

    This is the denominator used by the context-usage meter, the "compact
    now?" suggestion, and the auto-compaction trigger. It's intentionally
    smaller than the advertised max — past this point long-context
    benchmarks show measurable drops in instruction-following.
    """
    if not model:
        return DEFAULT_EFFECTIVE_CONTEXT_LIMIT
    if model in EFFECTIVE_CONTEXT_LIMITS:
        return EFFECTIVE_CONTEXT_LIMITS[model]
    for known, limit in EFFECTIVE_CONTEXT_LIMITS.items():
        if model.startswith(known):
            return limit
    return DEFAULT_EFFECTIVE_CONTEXT_LIMIT


# Models that REJECT a custom `temperature` value. The OpenAI API for these
# returns: "Unsupported value: 'temperature' does not support X with this
# model. Only the default (1) value is supported." For these models we
# must omit the temperature parameter entirely.
#
# Empirically (see backend/.env curl tests, April 2026):
#   gpt-5      / gpt-5-mini / gpt-5-nano / gpt-5.5  → temperature locked to 1
#   gpt-5.4                                          → custom temperature OK
#   claude-*                                         → custom temperature OK
#
# Add new entries here when OpenAI ships another temperature-locked model.
_TEMPERATURE_LOCKED_MODELS: set[str] = {
    "gpt-5",
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-5.5",
}


def supports_custom_temperature(model: str) -> bool:
    """Return False if this model rejects a non-default `temperature` value.

    Callers should omit the `temperature` arg from the API request when
    this returns False. (Don't pass `temperature=1` either — some SDKs
    still serialize it and the API isn't consistent on accepting it.)
    """
    if not model:
        return True
    if model in _TEMPERATURE_LOCKED_MODELS:
        return False
    # Prefix match for dated/aliased ids.
    for locked in _TEMPERATURE_LOCKED_MODELS:
        if model.startswith(locked + "-") or model == locked:
            return False
    return True


# ── Token usage logging ───────────────────────────────────────────────────────

async def log_token_usage(
    user_id: str,
    session_id: str,
    agent: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Log LLM token consumption. Fire-and-forget — never raises."""
    if not user_id or (input_tokens == 0 and output_tokens == 0):
        return
    try:
        from core.database import log_token_usage as _db_log
        await _db_log(user_id, session_id, agent, model, input_tokens, output_tokens)
    except Exception:
        pass  # non-critical


async def log_tool_call(
    user_id: str,
    session_id: str,
    agent: str,
    tool_name: str,
    duration_ms: int = 0,
    status: str = "ok",
    error: str | None = None,
) -> None:
    """Log a tool invocation. Fire-and-forget — never raises."""
    if not user_id:
        return
    try:
        from core.database import log_tool_call as _db_log
        await _db_log(user_id, session_id, agent, tool_name, duration_ms, status, error)
    except Exception:
        pass  # non-critical


def _resolve_key(session_key_name: str, env_var: str = "") -> str:
    """Resolve an API key from environment.

    Accepts both old 2-arg signature (_resolve_key("openai_api_key", "OPENAI_API_KEY"))
    and new 1-arg signature (_resolve_key("OPENAI_API_KEY")).
    """
    if env_var:
        return os.environ.get(env_var, "")
    return os.environ.get(session_key_name, "")


# ── OpenAI helpers ─────────────────────────────────────────────────────────────

def _openai_client(api_key: str):
    from openai import OpenAI
    # Route through Portkey when PORTKEY_API_KEY is set (else no-op kwargs).
    # Every OpenAI client built via this factory inherits gateway routing,
    # which means prompts/completions/tool_calls/tokens/latency all surface
    # in the Portkey dashboard without per-call instrumentation.
    from core.portkey import portkey_openai_kwargs
    return OpenAI(api_key=api_key, **portkey_openai_kwargs(api_key))


def _async_openai_client(api_key: str):
    from openai import AsyncOpenAI
    from core.portkey import portkey_openai_kwargs
    return AsyncOpenAI(api_key=api_key, **portkey_openai_kwargs(api_key, is_async=True))


async def llm_response(
    prompt: str,
    system: str,
    history: list[dict] | None = None,
    temperature: float = 0.7,
    model: str | None = None,
    label: str = "llm_response",
) -> tuple[str, list[dict]]:
    api_key = _resolve_key("OPENAI_API_KEY")
    chosen_model = model or GENERAL_MODEL

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    import time as _time
    _t0 = _time.monotonic()

    def _call() -> tuple[str, object | None]:
        import time
        client = _openai_client(api_key)
        last_err = None
        # Some gpt-5 variants only accept the default temperature — pass
        # the kwarg conditionally so we don't get the "unsupported_value"
        # 400 error.
        kwargs: dict = {"model": chosen_model, "messages": messages}
        if supports_custom_temperature(chosen_model):
            kwargs["temperature"] = temperature
        for attempt in range(5):
            try:
                response = client.chat.completions.create(**kwargs)
                return response.choices[0].message.content or "", getattr(response, "usage", None)
            except Exception as e:
                last_err = e
                if attempt < 4:
                    time.sleep(2 ** attempt)  # 1, 2, 4, 8s
        raise last_err

    loop = asyncio.get_event_loop()
    text, usage = await loop.run_in_executor(None, _call)

    # Per-session JSONL trail. No-op outside the pipeline_job entrypoint.
    try:
        from services.llm import record_llm_usage
        if usage is not None:
            record_llm_usage(
                provider="openai",
                model=chosen_model,
                label=label,
                prompt_tokens=getattr(usage, "prompt_tokens", None),
                completion_tokens=getattr(usage, "completion_tokens", None),
                total_tokens=getattr(usage, "total_tokens", None),
                elapsed_s=round(_time.monotonic() - _t0, 3),
            )
    except Exception:
        pass

    new_history = list(history or []) + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": text},
    ]
    return text, new_history


async def llm_stream(
    prompt: str,
    system: str,
    agent: str,
    conn,
    history: list[dict] | None = None,
    temperature: float = 0.7,
    label: str = "llm_stream",
) -> tuple[str, list[dict]]:
    api_key = _resolve_key("OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    client = _async_openai_client(api_key)
    full = ""

    import time as _time
    _t0 = _time.monotonic()
    # `include_usage` adds a final usage-only chunk to the stream so we can
    # record token counts after the response completes.
    stream = await client.chat.completions.create(
        model=GENERAL_MODEL,
        messages=messages,
        temperature=temperature,
        stream=True,
        stream_options={"include_usage": True},
    )
    usage_data = None
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta:
            delta = chunk.choices[0].delta.content or ""
            if delta:
                full += delta
                await conn.send({"type": "stream", "agent": agent, "text": delta})
        if getattr(chunk, "usage", None):
            usage_data = chunk.usage

    try:
        from services.llm import record_llm_usage
        if usage_data is not None:
            record_llm_usage(
                provider="openai",
                model=GENERAL_MODEL,
                label=label,
                prompt_tokens=getattr(usage_data, "prompt_tokens", None),
                completion_tokens=getattr(usage_data, "completion_tokens", None),
                total_tokens=getattr(usage_data, "total_tokens", None),
                elapsed_s=round(_time.monotonic() - _t0, 3),
                extra={"agent": agent, "streamed": True},
            )
    except Exception:
        pass

    new_history = list(history or []) + [
        {"role": "user",      "content": prompt},
        {"role": "assistant", "content": full},
    ]
    return full, new_history


async def llm_structured(
    prompt: str,
    response_model: Type[T],
    system: str,
    history: list[dict] | None = None,
    temperature: float = 0.7,
    label: str = "llm_structured",
) -> tuple[T, list[dict]]:
    api_key = _resolve_key("OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    schema = response_model.model_json_schema()

    import time as _time
    _t0 = _time.monotonic()

    def _call() -> tuple[str, object | None]:
        client = _openai_client(api_key)
        response = client.chat.completions.create(
            model=GENERAL_MODEL,
            messages=messages,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "schema": schema,
                    "strict": False,
                },
            },
        )
        return response.choices[0].message.content or "{}", getattr(response, "usage", None)

    loop = asyncio.get_event_loop()
    content, usage = await loop.run_in_executor(None, _call)

    try:
        from services.llm import record_llm_usage
        if usage is not None:
            record_llm_usage(
                provider="openai",
                model=GENERAL_MODEL,
                label=label,
                prompt_tokens=getattr(usage, "prompt_tokens", None),
                completion_tokens=getattr(usage, "completion_tokens", None),
                total_tokens=getattr(usage, "total_tokens", None),
                elapsed_s=round(_time.monotonic() - _t0, 3),
                extra={"schema": response_model.__name__},
            )
    except Exception:
        pass

    instance = response_model.model_validate_json(content)
    new_history = list(history or []) + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": content},
    ]
    return instance, new_history


# ── Anthropic helper ───────────────────────────────────────────────────────────

async def claude_stream(
    messages: list[dict],
    system: str = "",
    max_tokens: int = 4096,
) -> str:
    import anthropic

    api_key = _resolve_key("ANTHROPIC_API_KEY")
    client = anthropic.AsyncAnthropic(api_key=api_key)

    full = ""
    async with client.messages.stream(
        model=CODING_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=messages,
    ) as stream:
        async for chunk in stream.text_stream:
            full += chunk
    return full
