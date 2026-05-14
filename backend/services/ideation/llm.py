"""
noteweave/llm.py
────────────────
Unified LLM helpers for Noteweave.

Backend is selected at CLI startup via NOTEWEAVE_BACKEND env var:
  NOTEWEAVE_BACKEND=opensource   →  Ollama (local, curl-based, existing path)
  NOTEWEAVE_BACKEND=closesource  →  OpenAI gpt-5.4 (general) + Anthropic claude-sonnet-4-6 (coding)

All public functions keep the same signature so callers don't change:
  get_response_from_llm(prompt, client, model, system_message, ...) -> (str, history)
  get_batch_responses_from_llm(...)                                  -> (list[str], list[history])
  get_structured_response_from_llm(prompt, model, response_model, ...)

For close-source mode, the `model` argument is ignored (the backend picks the right model).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Any, Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# ── Backend selection ──────────────────────────────────────────────────────────
# Set by CLI at startup. Callers read NOTEWEAVE_BACKEND from env.
BACKEND: str = os.environ.get("NOTEWEAVE_BACKEND", "opensource")  # "opensource" | "closesource"

OLLAMA_BASE = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
MAX_NUM_TOKENS = 12000


# ── Available models ───────────────────────────────────────────────────────────

# Open-source: all Ollama models
AVAILABLE_LLMS_OPENSOURCE = [
    "ollama/glm-4.7-flash:latest",
    "ollama/glm-4.7-flash",
    "ollama/qwen3-coder:latest",
    "ollama/moondream:latest",
    "ollama/lfm2.5-thinking:latest",
    "ollama/qwen3:8b",
    "ollama/qwen3:32b",
    "ollama/qwen3:235b",
    "ollama/qwen3-coder:70b",
    "ollama/qwen3-coder:480b",
    "ollama/qwen2.5vl:8b",
    "ollama/qwen2.5vl:32b",
    "ollama/deepseek-r1:8b",
    "ollama/deepseek-r1:32b",
    "ollama/deepseek-r1:70b",
    "ollama/deepseek-r1:671b",
    "ollama/internvl3:8b",
    "ollama/internvl3:14b",
    "ollama/internvl2:8b",
    "ollama/blaifa/InternVL3",
    "ollama/blaifa/InternVL3:latest",
]

# Close-source: OpenAI + Anthropic
AVAILABLE_LLMS_CLOSESOURCE = [
    "openai/gpt-5.4",        # general: routing, ideation, writeup, chat, vision, extractor
    "anthropic/claude-sonnet-4-6", # coding agent (BFTS)
]

# Combined list (used by argparse choices etc.)
AVAILABLE_LLMS = AVAILABLE_LLMS_OPENSOURCE + AVAILABLE_LLMS_CLOSESOURCE


# ══════════════════════════════════════════════════════════════════════════════
# ── OPEN-SOURCE PATH (Ollama curl) ────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

def _gpu_env_for_model(model: str) -> dict[str, str]:
    raw = os.environ.get("OLLAMA_GPU_MAP", "").strip()
    if not raw:
        return {}
    bare = model.replace("ollama/", "")
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.rsplit(":", 1)
        if len(parts) != 2:
            continue
        name, gpu_str = parts[0].strip(), parts[1].strip()
        if name == bare or name == bare.split(":")[0]:
            try:
                gpu_ids = [int(g.strip()) for g in gpu_str.split("+")]
                return {"CUDA_VISIBLE_DEVICES": ",".join(str(g) for g in gpu_ids)}
            except ValueError:
                continue
    return {}


def _ollama_chat(
    model: str,
    messages: list[dict],
    temperature: float = 0.7,
    format_schema: dict | None = None,
) -> str:
    """Call Ollama /api/chat via streaming curl. Returns full response string."""
    bare_model = model.replace("ollama/", "")

    payload: dict[str, Any] = {
        "model": bare_model,
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": temperature,
            "num_predict": MAX_NUM_TOKENS,
        },
    }
    if format_schema is not None:
        payload["format"] = format_schema

    cmd = [
        "curl", "-s", "--no-buffer",
        "-X", "POST", f"{OLLAMA_BASE}/api/chat",
        "-H", "Content-Type: application/json",
        "-d", json.dumps(payload),
    ]

    env_override = _gpu_env_for_model(model)
    proc_env = {**os.environ, **env_override} if env_override else None
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=proc_env)
    full_content = ""
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            chunk = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        delta = chunk.get("message", {}).get("content", "")
        full_content += delta
        if delta:
            sys.stderr.write(delta)
            sys.stderr.flush()
        if chunk.get("done"):
            break
    proc.wait()
    sys.stderr.write("\n")
    sys.stderr.flush()
    return full_content


# ══════════════════════════════════════════════════════════════════════════════
# ── CLOSE-SOURCE PATH (OpenAI SDK) ───────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

def _openai_chat(
    messages: list[dict],
    temperature: float = 1.0,
    format_schema: dict | None = None,
) -> str:
    """Call OpenAI gpt-5.4 (default). Tokens stream to stderr for CLI visibility.

    When `format_schema` is provided, uses structured-output (no streaming).
    """
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL

    # Coalesce the messages list back into system + user. The existing
    # callers pass a single-user message; tolerate a system message too.
    system = ""
    user_parts: list[str] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if isinstance(content, list):
            # multipart (vision) — flatten text blocks
            content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
        content = content or ""
        if role == "system":
            system = (system + "\n\n" if system else "") + content
        elif role == "assistant":
            # ideation rarely uses prior assistant turns here; concat as user context
            user_parts.append(f"[earlier assistant]: {content}")
        else:
            user_parts.append(content)
    user_text = "\n\n".join(user_parts)

    llm = LLM(GENERAL_MODEL, max_tokens=MAX_NUM_TOKENS)

    if format_schema is not None:
        # Structured output via OpenAI json_schema response_format — the new
        # LLM class' structured() requires a Pydantic class. Here we got a
        # raw schema dict, so call OpenAI directly through a tiny helper.
        from utils.llm_utils import _resolve_key, _async_openai_client, require_key
        from core.portkey import portkey_extra_headers
        import asyncio as _asyncio
        api_key = require_key("OPENAI_API_KEY", provider_label="openai")
        client = _async_openai_client(api_key)
        async def _structured_call() -> str:
            kwargs: dict = {
                "model": GENERAL_MODEL,
                "messages": messages,
                "max_completion_tokens": MAX_NUM_TOKENS,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "structured_output",
                        "schema": format_schema,
                        "strict": False,
                    },
                },
            }
            pk = portkey_extra_headers("openai")
            if pk:
                kwargs["extra_headers"] = pk
            resp = await client.chat.completions.create(**kwargs)
            return (resp.choices[0].message.content or "") if resp.choices else ""
        return _asyncio.run(_structured_call())

    # Plain text: stream tokens to stderr for live CLI visibility.
    def _cb(delta: str) -> None:
        sys.stderr.write(delta)
        sys.stderr.flush()
    text = llm.stream_sync(
        system=system, user=user_text, on_chunk=_cb, label="ideation.openai_chat",
    )
    sys.stderr.write("\n")
    sys.stderr.flush()
    return text


# ══════════════════════════════════════════════════════════════════════════════
# ── PUBLIC API ────────────────────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

def _current_backend() -> str:
    """Read the backend from env (can be changed at startup by CLI)."""
    return os.environ.get("NOTEWEAVE_BACKEND", "opensource")


def get_batch_responses_from_llm(
    prompt: str,
    client: Any,
    model: str,
    system_message: str,
    print_debug: bool = False,
    msg_history: list[dict] | None = None,
    temperature: float = 0.7,
    n_responses: int = 1,
) -> tuple[list[str], list[list[dict[str, Any]]]]:
    if msg_history is None:
        msg_history = []

    new_msg_history = msg_history + [{"role": "user", "content": prompt}]

    backend = _current_backend()
    contents: list[str] = []

    if backend == "closesource":
        messages = [{"role": "system", "content": system_message}] + new_msg_history if system_message else new_msg_history
        for _ in range(n_responses):
            content = _openai_chat(messages, temperature)
            contents.append(content)
    else:
        # opensource: Ollama
        if not model.startswith("ollama/"):
            model = f"ollama/{model}"
        messages = [{"role": "system", "content": system_message}] + new_msg_history
        for _ in range(n_responses):
            content = _ollama_chat(model, messages, temperature)
            contents.append(content)

    new_msg_histories = [
        new_msg_history + [{"role": "assistant", "content": c}] for c in contents
    ]

    if print_debug:
        print()
        print("*" * 20 + " LLM START " + "*" * 20)
        for j, m in enumerate(new_msg_histories[0]):
            print(f'{j}, {m["role"]}: {m["content"]}')
        print(contents)
        print("*" * 21 + " LLM END " + "*" * 21)
        print()

    return contents, new_msg_histories


def get_response_from_llm(
    prompt: str,
    client: Any,
    model: str,
    system_message: str,
    print_debug: bool = False,
    msg_history: list[dict] | None = None,
    temperature: float = 0.7,
) -> tuple[str, list[dict[str, Any]]]:
    contents, new_msg_histories = get_batch_responses_from_llm(
        prompt=prompt,
        client=client,
        model=model,
        system_message=system_message,
        print_debug=print_debug,
        msg_history=msg_history,
        temperature=temperature,
        n_responses=1,
    )
    return contents[0], new_msg_histories[0]


def get_structured_response_from_llm(
    prompt: str,
    model: str,
    response_model: Type[T],
    system_message: str = "",
    msg_history: list[dict] | None = None,
    temperature: float = 0.7,
) -> tuple[T, list[dict]]:
    """
    Call LLM with a Pydantic schema for structured output.
    - Ollama: uses `format` parameter (guaranteed JSON, no regex)
    - OpenAI: uses response_format with json_schema
    Returns (validated_pydantic_instance, updated_msg_history).
    """
    if msg_history is None:
        msg_history = []

    messages: list[dict] = []
    if system_message:
        messages.append({"role": "system", "content": system_message})
    messages.extend(msg_history)
    messages.append({"role": "user", "content": prompt})

    schema = response_model.model_json_schema()
    backend = _current_backend()

    if backend == "closesource":
        content = _openai_chat(messages, temperature, format_schema=schema)
    else:
        if not model.startswith("ollama/"):
            model = f"ollama/{model}"
        content = _ollama_chat(model, messages, temperature, format_schema=schema)

    # Strip trailing characters that confuse Pydantic's JSON parser
    # (some models append a newline or extra text after the closing brace)
    clean = content.strip()
    # Find the outermost JSON object and discard anything after it
    brace_depth = 0
    end_idx = len(clean)
    for i, ch in enumerate(clean):
        if ch == '{':
            brace_depth += 1
        elif ch == '}':
            brace_depth -= 1
            if brace_depth == 0:
                end_idx = i + 1
                break
    clean = clean[:end_idx]

    instance = response_model.model_validate_json(clean)
    new_history = msg_history + [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": clean},
    ]
    return instance, new_history


# ── JSON extraction ────────────────────────────────────────────────────────────

def extract_json_between_markers(llm_output: str) -> dict | None:
    llm_output = re.sub(r"<think>.*?</think>", "", llm_output, flags=re.DOTALL).strip()

    matches = re.findall(r"```json\s*(.*?)```", llm_output, re.DOTALL)

    if not matches:
        matches = re.findall(r"<JSON>\s*(.*?)\s*</JSON>", llm_output, re.DOTALL)

    if not matches:
        matches = re.findall(r"```\s*(.*?)```", llm_output, re.DOTALL)

    if not matches:
        matches = re.findall(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)?\}", llm_output, re.DOTALL)

    for json_string in matches:
        json_string = json_string.strip()
        try:
            return json.loads(json_string)
        except json.JSONDecodeError:
            try:
                json_string_clean = re.sub(r"[\x00-\x1F\x7F]", "", json_string)
                return json.loads(json_string_clean)
            except json.JSONDecodeError:
                continue

    return None


# ── Client factory (backward compat) ──────────────────────────────────────────

def create_client(model: str) -> tuple[Any, str]:
    """
    Create a placeholder client for the given model name.
    For close-source mode, returns (None, model) — backend is auto-selected.
    For open-source mode, validates ollama/ prefix.
    """
    backend = _current_backend()
    if backend == "closesource":
        print(f"[close-source] Using OpenAI gpt-5.4 (general) / Anthropic claude-sonnet-4-6 (coding).")
        return None, model
    else:
        if not model.startswith("ollama/"):
            raise ValueError(
                f"Only Ollama models are supported in open-source mode (prefix with 'ollama/'). Got: {model}"
            )
        print(f"Using Ollama with model {model} (curl).")
        return None, model
