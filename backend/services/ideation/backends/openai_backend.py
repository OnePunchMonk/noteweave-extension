"""
noteweave/backends/openai_backend.py
────────────────────────────────────
OpenAI backend for Noteweave close-source mode.

Used for:
  - Routing / orchestration
  - Ideation / hypothesis generation
  - Writeup / report generation
  - Chat
  - Vision / plot analysis  (via GPT-4.1-mini vision)
  - Extractor (paragraph condensation + review synthesis)

Structured output: uses response_format={"type":"json_schema",...} for Pydantic models.
"""

import asyncio
import base64
import io
import json
import os
from typing import Any, Type, TypeVar

from pydantic import BaseModel

try:
    from openai import AsyncOpenAI, OpenAI
except ImportError:
    raise ImportError("openai package not installed. Run: pip install openai")

T = TypeVar("T", bound=BaseModel)

# ── Model names ────────────────────────────────────────────────────────────────
OPENAI_GENERAL_MODEL = "gpt-5.4"   # routing, ideation, writeup, chat, vision, extractor

# ── Clients (lazy singletons) ──────────────────────────────────────────────────
_sync_client: "OpenAI | None" = None
_async_client: "AsyncOpenAI | None" = None


def _get_sync_client() -> "OpenAI":
    global _sync_client
    if _sync_client is None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise EnvironmentError("OPENAI_API_KEY env var is not set.")
        from core.portkey import portkey_openai_kwargs
        _sync_client = OpenAI(api_key=api_key, **portkey_openai_kwargs(api_key))
    return _sync_client


def _get_async_client() -> "AsyncOpenAI":
    global _async_client
    if _async_client is None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise EnvironmentError("OPENAI_API_KEY env var is not set.")
        from core.portkey import portkey_openai_kwargs
        _async_client = AsyncOpenAI(api_key=api_key, **portkey_openai_kwargs(api_key, is_async=True))
    return _async_client


# ── Sync chat ──────────────────────────────────────────────────────────────────

def call_openai_chat(
    messages: list[dict],
    model: str = OPENAI_GENERAL_MODEL,
    temperature: float = 1.0,
    max_tokens: int = 12000,
    stream: bool = False,
) -> str:
    """
    Sync OpenAI chat call. Returns full content string.
    If stream=True, prints tokens to stderr as they arrive (for CLI live display).
    Note: gpt-4.1-mini / gpt-5.4 only support the default temperature (1).
    """
    client = _get_sync_client()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max_tokens,
        "stream": stream,
    }

    if stream:
        response = client.chat.completions.create(**kwargs)
        full = ""
        import sys
        for chunk in response:
            delta = chunk.choices[0].delta.content or ""
            full += delta
            if delta:
                sys.stderr.write(delta)
                sys.stderr.flush()
        sys.stderr.write("\n")
        sys.stderr.flush()
        return full
    else:
        response = client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""


# ── Async chat ─────────────────────────────────────────────────────────────────

async def call_openai_chat_async(
    messages: list[dict],
    model: str = OPENAI_GENERAL_MODEL,
    temperature: float = 1.0,
    max_tokens: int = 200_000,
) -> str | None:
    """
    Async OpenAI chat call (used by extractor for concurrent paragraph condensation).
    Returns content string or None on error.
    Note: temperature parameter is accepted for API compatibility but not passed to the model.
    """
    try:
        client = _get_async_client()
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            max_completion_tokens=max_tokens,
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


# ── Structured output (Pydantic) ───────────────────────────────────────────────

def get_openai_structured(
    prompt: str,
    response_model: Type[T],
    system_message: str = "",
    msg_history: list[dict] | None = None,
    model: str = OPENAI_GENERAL_MODEL,
    temperature: float = 1.0,
) -> tuple[T, list[dict]]:
    """
    Call OpenAI with JSON schema enforcement via response_format.
    Returns (validated_pydantic_instance, updated_msg_history).
    Note: temperature not passed — model only supports default (1).
    """
    if msg_history is None:
        msg_history = []

    messages: list[dict] = []
    if system_message:
        messages.append({"role": "system", "content": system_message})
    messages.extend(msg_history)
    messages.append({"role": "user", "content": prompt})

    client = _get_sync_client()
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": response_model.model_json_schema(),
                "strict": False,
            },
        },
    )
    content = response.choices[0].message.content or "{}"
    instance = response_model.model_validate_json(content)
    new_history = msg_history + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": content},
    ]
    return instance, new_history


# ── Vision ─────────────────────────────────────────────────────────────────────

def _encode_image(image_path: str) -> str:
    """Convert image file to base64 JPEG string."""
    try:
        from PIL import Image
        with Image.open(image_path) as img:
            if img.mode == "RGBA":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG")
            return base64.b64encode(buf.getvalue()).decode("utf-8")
    except ImportError:
        # Fallback: read raw bytes
        with open(image_path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")


def call_openai_vision(
    text: str,
    image_paths: list[str],
    system_message: str = "",
    model: str = OPENAI_GENERAL_MODEL,
    temperature: float = 1.0,
    max_images: int = 25,
    msg_history: list[dict] | None = None,
) -> tuple[str, list[dict]]:
    """
    Vision call via OpenAI. Images are embedded as base64 data URIs.
    Returns (content_str, updated_msg_history).
    Note: temperature not passed — model only supports default (1).
    """
    if msg_history is None:
        msg_history = []

    content: list[dict] = [{"type": "text", "text": text}]
    for path in image_paths[:max_images]:
        b64 = _encode_image(path)
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "auto"},
        })

    user_msg = {"role": "user", "content": content}
    new_history = msg_history + [user_msg]

    messages: list[dict] = []
    if system_message:
        messages.append({"role": "system", "content": system_message})
    messages.extend(new_history)

    client = _get_sync_client()
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        max_tokens=4096,
    )
    reply = response.choices[0].message.content or ""
    new_history = new_history + [{"role": "assistant", "content": reply}]
    return reply, new_history


# ── Streaming helper (for CLI live display) ────────────────────────────────────

def stream_openai_chat(
    messages: list[dict],
    model: str = OPENAI_GENERAL_MODEL,
    max_tokens: int = 12000,
) -> str:
    """
    Stream OpenAI chat response token-by-token.
    Writes tokens to stderr (same pattern as Ollama curl streaming).
    Returns full assembled string.
    """
    import sys
    client = _get_sync_client()
    stream = client.chat.completions.create(
        model=model,
        messages=messages,
        max_completion_tokens=max_tokens,
        stream=True,
    )
    full = ""
    for chunk in stream:
        delta = chunk.choices[0].delta.content or ""
        full += delta
        if delta:
            sys.stderr.write(delta)
            sys.stderr.flush()
    sys.stderr.write("\n")
    sys.stderr.flush()
    return full
