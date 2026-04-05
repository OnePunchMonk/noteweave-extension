"""
utils/llm_utils.py — Async LLM helpers for the NoteWeave backend.

Keys are read from os.environ (loaded from .env at startup via config.py).
"""
from __future__ import annotations

import asyncio
import os
from typing import Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# ── Model config ───────────────────────────────────────────────────────────────
GENERAL_MODEL = "gpt-5.4-nano"
CODING_MODEL  = "claude-sonnet-4-6"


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
    api_key = _resolve_key("OPENAI_API_KEY")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    def _call() -> str:
        import time
        client = _openai_client(api_key)
        last_err = None
        for attempt in range(5):
            try:
                response = client.chat.completions.create(
                    model=GENERAL_MODEL,
                    messages=messages,
                    temperature=temperature,
                )
                return response.choices[0].message.content or ""
            except Exception as e:
                last_err = e
                if attempt < 4:
                    time.sleep(2 ** attempt)  # 1, 2, 4, 8s
        raise last_err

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
    conn,
    history: list[dict] | None = None,
    temperature: float = 0.7,
) -> tuple[str, list[dict]]:
    api_key = _resolve_key("OPENAI_API_KEY")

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
    api_key = _resolve_key("OPENAI_API_KEY")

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


# ── Tool-calling streaming helper ─────────────────────────────────────────────

async def llm_with_tools(
    prompt: str,
    system: str,
    agent: str,
    conn,
    history: list[dict] | None = None,
    temperature: float = 0.7,
    tools: list[dict] | None = None,
) -> tuple[str, list[dict]]:
    from utils.tools import ToolExecutor

    if tools is None:
        from utils.tools import tools_for
        tools = tools_for(agent)

    executor = ToolExecutor(conn, agent)
    api_key = _resolve_key("OPENAI_API_KEY")
    client = _async_openai_client(api_key)

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(history or [])
    messages.append({"role": "user", "content": prompt})

    full_text = ""

    while True:
        stream = await client.chat.completions.create(
            model=GENERAL_MODEL,
            messages=messages,
            temperature=temperature,
            tools=tools,
            tool_choice="auto",
            stream=True,
        )

        text_buf = ""
        tool_calls_buf: dict[int, dict] = {}
        finish_reason: str | None = None

        async for chunk in stream:
            choice = chunk.choices[0] if chunk.choices else None
            if not choice:
                continue
            if choice.finish_reason:
                finish_reason = choice.finish_reason
            delta = choice.delta

            if delta.content:
                text_buf += delta.content
                await conn.send({"type": "stream", "agent": agent, "text": delta.content})

            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    if idx not in tool_calls_buf:
                        tool_calls_buf[idx] = {"id": "", "name": "", "arguments": ""}
                    if tc.id:
                        tool_calls_buf[idx]["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            tool_calls_buf[idx]["name"] += tc.function.name
                        if tc.function.arguments:
                            tool_calls_buf[idx]["arguments"] += tc.function.arguments

        full_text += text_buf

        if not tool_calls_buf or finish_reason == "stop":
            messages.append({"role": "assistant", "content": text_buf})
            break

        oai_tool_calls = [
            {
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": tc["arguments"]},
            }
            for tc in sorted(tool_calls_buf.values(), key=lambda x: list(tool_calls_buf.values()).index(x))
        ]
        messages.append({
            "role": "assistant",
            "content": text_buf or None,
            "tool_calls": oai_tool_calls,
        })

        for tc in tool_calls_buf.values():
            await conn.send({
                "type": "tool_call",
                "agent": agent,
                "tool": tc["name"],
                "args": tc["arguments"],
            })

            result = await executor.execute(tc["name"], tc["arguments"])

            await conn.send({
                "type": "tool_result",
                "agent": agent,
                "tool": tc["name"],
                "result": result[:2000],
            })

            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": result,
            })

    new_history = list(history or []) + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": full_text},
    ]
    return full_text, new_history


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
