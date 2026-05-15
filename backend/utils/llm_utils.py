"""
utils/llm_utils.py — Shared helpers for the noteweave LLM stack.

After the Phase 1-9 consolidation, the actual LLM-calling code lives in
`services/llm/client.py` (the unified `LLM` class). This module is now
only:

  - Model constants (GENERAL_MODEL, CODING_MODEL, SUMMARIZER_MODEL)
  - Per-model context-window tables + lookup helpers
  - supports_custom_temperature quirks (gpt-5 family)
  - BYOK key resolution (_resolve_key, require_key, BYOKMissingKeyError, BYOKInvalidKeyError)
  - Auth-error sniffer (_is_auth_error)
  - Client factories used by services/llm/client.py (_openai_client, _anthropic_client, async variants)
  - Token + tool-call usage loggers (log_token_usage, log_tool_call)

If you need to make an LLM call, import `LLM` from services.llm.client.
This module is the plumbing those calls run on top of.

Keys are read from os.environ (loaded from .env at startup via config.py),
or from the per-session BYOK ContextVar when active.
"""
from __future__ import annotations

import os
from typing import TypeVar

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


# Models that REJECT a custom `temperature` value. The OpenAI API returns
# "Unsupported value: 'temperature' does not support X with this model.
# Only the default (1) value is supported." Anthropic returns "`temperature`
# is deprecated for this model." For these we must omit `temperature`.
#
# Per OpenAI docs (May 2026): all gpt-5 reasoning models disable sampling
# (temperature, top_p) because generation involves multiple rounds of
# internal reasoning/verification that break under external sampling. Use
# reasoning_effort + verbosity to steer output instead.
#
# Per Anthropic docs (May 2026): Opus 4.7 samples adaptively and deprecates
# temperature. Sonnet 4.6 and Haiku 4.5 still accept custom temperature.
#
#   gpt-5 / gpt-5-mini / gpt-5-nano / gpt-5.4 / gpt-5.5 → locked to 1
#   claude-opus-4-7                                     → locked (deprecated)
#   claude-sonnet-4-6 / claude-haiku-4-5                → custom temp OK
_TEMPERATURE_LOCKED_MODELS: set[str] = {
    "gpt-5",
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-5.4",
    "gpt-5.5",
    "claude-opus-4-7",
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


# ── BYOK key resolution ──────────────────────────────────────────────────────

def _resolve_key(session_key_name: str, env_var: str = "") -> str:
    """Resolve an API key.

    BYOK precedence:
      1. If the current ContextVar (`core.byok_context.current_byok`) holds a
         BYOKKeys with `use_platform=False` and a non-empty value for the
         requested provider, return that value.
      2. Otherwise fall back to os.environ (server/platform key).

    Accepts both old 2-arg signature (_resolve_key("openai_api_key", "OPENAI_API_KEY"))
    and new 1-arg signature (_resolve_key("OPENAI_API_KEY")).
    """
    env_name = env_var or session_key_name
    try:
        from core.byok_context import get_byok
        byok = get_byok()
        if byok is not None and byok.is_active():
            v = byok.for_env(env_name)
            if v:
                return v
            # BYOK is on but no key for this provider. Return empty so the
            # caller's `require_key()` raises a clean BYOKMissingKeyError —
            # never silently fall back to platform keys when the user said
            # "use my keys".
            return ""
    except Exception:
        # Defensive: never break LLM resolution due to a context-var bug.
        pass
    return os.environ.get(env_name, "")


class BYOKMissingKeyError(RuntimeError):
    """BYOK is active but the user did not provide a key for the needed provider."""

    def __init__(self, provider: str):
        self.provider = provider
        super().__init__(
            f"Bring-Your-Own-Key is enabled but no {provider} key is configured. "
            f"Add one in Noteweave Settings or switch to platform keys."
        )


class BYOKInvalidKeyError(RuntimeError):
    """BYOK key was provided but the provider rejected it (401/403)."""

    def __init__(self, provider: str, original: Exception | None = None):
        self.provider = provider
        self.original = original
        super().__init__(
            f"Your {provider} key was rejected by the provider. "
            f"Update it in Noteweave Settings or switch to platform keys."
        )


def _is_auth_error(exc: BaseException) -> bool:
    """Heuristic: detect provider-side 401/403 across OpenAI + Anthropic SDKs."""
    name = type(exc).__name__.lower()
    if "authentication" in name or "permission" in name:
        return True
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        return True
    msg = str(exc).lower()
    return (
        "invalid api key" in msg
        or "incorrect api key" in msg
        or "authentication" in msg and ("401" in msg or "403" in msg)
    )


def require_key(env_var: str, *, provider_label: str = "") -> str:
    """Resolve and return a non-empty key, or raise BYOKMissingKeyError when
    BYOK is active and the value is empty.

    Falls back to a generic RuntimeError when BYOK is NOT active and the
    server env var is unset — that's a server config bug, not a user bug.
    """
    key = _resolve_key(env_var)
    if key:
        return key
    label = provider_label or env_var.replace("_API_KEY", "").lower()
    try:
        from core.byok_context import get_byok
        if (b := get_byok()) is not None and b.is_active():
            raise BYOKMissingKeyError(label)
    except BYOKMissingKeyError:
        raise
    except Exception:
        pass
    raise RuntimeError(f"{env_var} is not set on the server.")


# ── Provider SDK client factories ────────────────────────────────────────────
#
# These are the lowest-level constructors. Everything (the unified LLM class,
# the few remaining direct-SDK callers like bfts.py) builds clients via these
# so Portkey routing + BYOK key resolution land in one place.

def _openai_client(api_key: str):
    from openai import OpenAI
    from core.portkey import portkey_openai_kwargs
    return OpenAI(api_key=api_key, **portkey_openai_kwargs(api_key))


def _async_openai_client(api_key: str):
    from openai import AsyncOpenAI
    from core.portkey import portkey_openai_kwargs
    return AsyncOpenAI(api_key=api_key, **portkey_openai_kwargs(api_key, is_async=True))


def _anthropic_client(api_key: str):
    import anthropic
    from core.portkey import portkey_anthropic_kwargs
    return anthropic.Anthropic(api_key=api_key, **portkey_anthropic_kwargs(api_key))


def _async_anthropic_client(api_key: str):
    import anthropic
    from core.portkey import portkey_anthropic_kwargs
    return anthropic.AsyncAnthropic(api_key=api_key, **portkey_anthropic_kwargs(api_key, is_async=True))
