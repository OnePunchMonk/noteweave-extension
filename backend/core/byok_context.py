"""
core/byok_context.py — ContextVar carrying the active user's BYOK keys
through the LLM call stack.

`current_byok` is None when the user is on platform keys (default). When
set, `_resolve_key()` in utils/llm_utils.py consults it before falling
back to os.environ. The handler that sets it (WS connect, RQ worker
bootstrap) is responsible for clearing it on disconnect / job exit.

A BYOKKeys object with use_platform=True is treated as "explicitly on
platform keys" — same as None, but distinguishes "user toggled platform
mode" from "no record exists yet".
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class BYOKKeys:
    user_id: str = ""
    openai: str = ""
    anthropic: str = ""
    s2: str = ""
    use_platform: bool = True

    def __repr__(self) -> str:
        def _mask(v: str) -> str:
            return f"<{len(v)}>" if v else "<empty>"
        return (
            f"BYOKKeys(user_id={self.user_id!r}, "
            f"openai={_mask(self.openai)}, "
            f"anthropic={_mask(self.anthropic)}, "
            f"s2={_mask(self.s2)}, "
            f"use_platform={self.use_platform})"
        )

    def is_active(self) -> bool:
        """True if the backend should prefer these keys over env vars."""
        return (not self.use_platform) and bool(
            self.openai or self.anthropic or self.s2
        )

    def for_env(self, env_var: str) -> str:
        """Return the BYOK value for an env-var-style name, or '' if absent."""
        if env_var == "OPENAI_API_KEY":
            return self.openai
        if env_var == "ANTHROPIC_API_KEY":
            return self.anthropic
        if env_var == "S2_API_KEY":
            return self.s2
        return ""


current_byok: ContextVar[BYOKKeys | None] = ContextVar("current_byok", default=None)

# Active agent's chosen model_id. Set by BaseAgent.run() before the provider
# loop, reset on exit. Infra helpers (chat_title, rerank, query_generator,
# paperclip_router, compaction, etc.) called from within the agent's call
# stack consult this so they inherit the user's per-agent model pick — e.g.
# if the user picked a Claude model for exploration, the MECE query expander
# fired by exploration also runs on Claude.
current_agent_model: ContextVar[str] = ContextVar("current_agent_model", default="")


def get_byok() -> BYOKKeys | None:
    return current_byok.get()


def get_agent_model() -> str:
    return current_agent_model.get()


def set_agent_model(model_id: str) -> object:
    return current_agent_model.set(model_id or "")


def reset_agent_model(token: object) -> None:
    current_agent_model.reset(token)  # type: ignore[arg-type]


def set_byok(keys: BYOKKeys | None) -> object:
    """Set the active BYOK context. Returns a token; pass it to reset_byok()
    to restore the previous value (use with try/finally)."""
    return current_byok.set(keys)


def reset_byok(token: object) -> None:
    current_byok.reset(token)  # type: ignore[arg-type]


# ── Infra-model picker ─────────────────────────────────────────────────────
#
# Internal helper calls (query_generator, paperclip_router, fusion rerank,
# history compaction) default to small/cheap OpenAI models (gpt-5-nano,
# gpt-5.4, gpt-5-mini). When the user is on BYOK with ONLY their
# Anthropic key set, those calls would fail with BYOKMissingKeyError.
#
# `pick_infra_model(openai_default, claude_default)` returns the right
# model for the current BYOK state:
#   - BYOK off → openai_default (server pays)
#   - BYOK on, only Anthropic key set → claude_default
#   - BYOK on, only OpenAI key set → openai_default
#   - BYOK on, both keys set → openai_default (prefer cheap OpenAI infra)
#   - BYOK on, no keys set → openai_default (will surface the BYOK error
#     to the user, which is fine — they need to add a key anyway)

_DEFAULT_CLAUDE_INFRA = "claude-haiku-4-5"


def pick_infra_model(openai_default: str, claude_default: str = _DEFAULT_CLAUDE_INFRA) -> str:
    """Return the model id an internal helper should use, given current state.

    Resolution order:
      1. `current_agent_model` ContextVar — set by the active agent's run()
         so its infra calls (rerank, query_generator, plan_query, etc.)
         inherit the user's per-agent model pick.
      2. BYOK state — Anthropic-only BYOK swaps the OpenAI default for the
         Claude default.
      3. `openai_default` — the helper's hardcoded fallback.
    """
    active_agent_model = get_agent_model()
    if active_agent_model:
        return active_agent_model
    keys = get_byok()
    if keys is None or not keys.is_active():
        return openai_default
    has_openai = bool(keys.openai)
    has_anthropic = bool(keys.anthropic)
    if has_anthropic and not has_openai:
        return claude_default
    return openai_default
