"""
routes/bfts.py — LLM proxy endpoint for BFTS running on client side.

POST /bfts/llm — receives an LLM request from the client-side BFTS runner,
calls the configured LLM backend (OpenAI/Anthropic), and returns the response.
This way BFTS doesn't need its own API keys — it uses the server's.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from routes._deps import require_auth
from utils.llm_utils import _resolve_key, _async_openai_client, GENERAL_MODEL, CODING_MODEL

router = APIRouter(prefix="/bfts", tags=["bfts"])


class BftsLlmRequest(BaseModel):
    system: str | None = None
    user: str | None = None
    model: str = ""
    temperature: float = 0.7
    func_spec: dict | None = None
    max_tokens: int | None = None


class BftsLlmResponse(BaseModel):
    content: str
    model_used: str


@router.post("/llm")
async def bfts_llm_proxy(
    req: BftsLlmRequest,
    user: dict = Depends(require_auth),
) -> BftsLlmResponse:
    """
    LLM proxy for BFTS. All BFTS work is code-related, so Claude is the
    default. Only routes to OpenAI if the model hint explicitly says "openai".
    """
    model_hint = req.model.lower() if req.model else ""

    if "openai" in model_hint or "gpt" in model_hint:
        content = await _call_openai(req)
        model_used = GENERAL_MODEL
    else:
        # Default: Claude for all BFTS code generation, analysis, feedback
        content = await _call_anthropic(req)
        model_used = CODING_MODEL

    return BftsLlmResponse(content=content, model_used=model_used)


async def _call_openai(req: BftsLlmRequest) -> str:
    """Call OpenAI for general BFTS tasks, with retry."""
    import asyncio
    import openai

    api_key = _resolve_key("OPENAI_API_KEY")
    client = _async_openai_client(api_key)

    messages: list[dict] = []
    if req.system:
        messages.append({"role": "system", "content": req.system})
    if req.user:
        messages.append({"role": "user", "content": req.user})

    kwargs: dict = {
        "model": GENERAL_MODEL,
        "messages": messages,
        "temperature": req.temperature,
    }
    if req.max_tokens:
        kwargs["max_tokens"] = req.max_tokens

    if req.func_spec:
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": req.func_spec.get("name", "output"),
                "schema": req.func_spec.get("json_schema", {}),
                "strict": False,
            },
        }

    last_err = None
    for attempt in range(5):
        try:
            response = await client.chat.completions.create(**kwargs)
            return response.choices[0].message.content or ""
        except (openai.APIConnectionError, openai.APITimeoutError) as e:
            last_err = e
            if attempt < 4:
                await asyncio.sleep(2 ** attempt)
    raise last_err


async def _call_anthropic(req: BftsLlmRequest) -> str:
    """Call Anthropic Claude for coding tasks, with retry."""
    import anthropic
    import asyncio

    api_key = _resolve_key("ANTHROPIC_API_KEY")
    client = anthropic.AsyncAnthropic(api_key=api_key)

    kwargs: dict = {
        "model": CODING_MODEL,
        "max_tokens": req.max_tokens or 8192,
        "temperature": req.temperature,
        "messages": [],
    }

    if req.system and req.user:
        kwargs["system"] = req.system
    if req.user:
        kwargs["messages"].append({"role": "user", "content": req.user})
    elif req.system:
        # No user message — put system content as user message instead
        # (Anthropic requires at least one message in the messages array)
        kwargs["messages"].append({"role": "user", "content": req.system if isinstance(req.system, str) else str(req.system)})

    last_err = None
    for attempt in range(5):
        try:
            response = await client.messages.create(**kwargs)
            content = ""
            for block in response.content:
                if hasattr(block, "text"):
                    content += block.text
            return content
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
            last_err = e
            if attempt < 4:
                await asyncio.sleep(2 ** attempt)
    raise last_err
