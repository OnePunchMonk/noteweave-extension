"""
utils/llm_utils.py — Async LLM helpers for the extension backend.

All calls go directly to OpenAI / Anthropic APIs — bypassing noteweave's
singleton-cached clients so per-session BYOK keys work correctly.

Per-session BYOK support
------------------------
Call `set_session_keys(user_keys_dict)` inside the session's asyncio task
before creating any sub-tasks or executor calls.  asyncio.create_task() and
run_in_executor() both copy the current Context, so the ContextVar value
propagates automatically into all descendant tasks and thread-pool workers.
"""
from __future__ import annotations

import asyncio
import os
from contextvars import ContextVar
from typing import Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# ── Model config ───────────────────────────────────────────────────────────────
GENERAL_MODEL = "gpt-5.4-nano"       # planner, hypothesis, draft, reviewer
CODING_MODEL  = "claude-sonnet-4-6"  # coding agent — strong code gen, cost-effective

# ── Per-session key store ──────────────────────────────────────────────────────
# Populated by set_session_keys() in graph_runner.py before create_task().
# Inherits into child tasks / executor threads automatically via Context copy.
_session_keys: ContextVar[dict] = ContextVar("session_keys", default={})


def set_session_keys(keys: dict) -> None:
    """Call once per session task, before any LLM calls, to register BYOK keys."""
    _session_keys.set(keys)


def _resolve_key(session_key_name: str, env_var: str) -> str:
    """Return the user-supplied key if present, otherwise fall back to env."""
    keys = _session_keys.get()
    return keys.get(session_key_name) or os.environ.get(env_var, "")


# ── OpenAI helpers ─────────────────────────────────────────────────────────────

def _openai_client(api_key: str):
    from openai import OpenAI
    return OpenAI(api_key=api_key)


def _async_openai_client(api_key: str):
    from openai import AsyncOpenAI
    return AsyncOpenAI(api_key=api_key)


async def llm_response(
    prompt: str,
    system: str,
    history: list[dict] | None = None,
    temperature: float = 0.7,
) -> tuple[str, list[dict]]:
    """
    Async OpenAI chat call for general (non-coding) tasks.
    Creates a fresh client per call so BYOK keys are always respected.
    Returns (text, updated_history).
    """
    api_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    def _call() -> str:
        client = _openai_client(api_key)
        response = client.chat.completions.create(
            model=GENERAL_MODEL,
            messages=messages,
            temperature=temperature,
        )
        return response.choices[0].message.content or ""

    loop = asyncio.get_event_loop()
    text = await loop.run_in_executor(None, _call)

    new_history = list(history or []) + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": text},
    ]
    return text, new_history


async def llm_stream(
    prompt: str,
    system: str,
    agent: str,
    conn,                           # core.session.ConnectionState
    history: list[dict] | None = None,
    temperature: float = 0.7,
) -> tuple[str, list[dict]]:
    """
    Async OpenAI streaming call — sends each token directly to the WebSocket
    as it arrives (real streaming, not fake chunking).
    Returns (full_text, updated_history).
    """
    api_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    client = _async_openai_client(api_key)
    full = ""

    stream = await client.chat.completions.create(
        model=GENERAL_MODEL,
        messages=messages,
        temperature=temperature,
        stream=True,
    )
    async for chunk in stream:
        delta = chunk.choices[0].delta.content or ""
        if delta:
            full += delta
            await conn.send({"type": "stream", "agent": agent, "text": delta})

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
) -> tuple[T, list[dict]]:
    """
    Async OpenAI structured output call (json_schema response_format).
    Returns (pydantic_instance, updated_history).
    """
    api_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    schema = response_model.model_json_schema()

    def _call() -> str:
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
        return response.choices[0].message.content or "{}"

    loop = asyncio.get_event_loop()
    content = await loop.run_in_executor(None, _call)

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
    """
    Direct async Anthropic streaming call — used by the coding agent.
    Returns the full response text.
    Uses the per-session Anthropic key if available.
    """
    import anthropic

    api_key = _resolve_key("anthropic_api_key", "ANTHROPIC_API_KEY")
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
