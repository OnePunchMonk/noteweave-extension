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
    LLM proxy for BFTS. Routes to the appropriate backend based on the
    model hint in the request. Falls back to the coding model (Claude)
    for code generation tasks.
    """
    # Determine which model to use
    model_hint = req.model.lower() if req.model else ""

    if "claude" in model_hint or "anthropic" in model_hint or "code" in model_hint:
        content = await _call_anthropic(req)
        model_used = CODING_MODEL
    else:
        content = await _call_openai(req)
        model_used = GENERAL_MODEL

    return BftsLlmResponse(content=content, model_used=model_used)


async def _call_openai(req: BftsLlmRequest) -> str:
    """Call OpenAI for general BFTS tasks."""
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
        # Structured output
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": req.func_spec.get("name", "output"),
                "schema": req.func_spec.get("json_schema", {}),
                "strict": False,
            },
        }

    response = await client.chat.completions.create(**kwargs)
    return response.choices[0].message.content or ""


async def _call_anthropic(req: BftsLlmRequest) -> str:
    """Call Anthropic Claude for coding tasks."""
    import anthropic

    api_key = _resolve_key("ANTHROPIC_API_KEY")
    client = anthropic.AsyncAnthropic(api_key=api_key)

    kwargs: dict = {
        "model": CODING_MODEL,
        "max_tokens": req.max_tokens or 8192,
        "temperature": req.temperature,
        "messages": [],
    }

    if req.system:
        kwargs["system"] = req.system
    if req.user:
        kwargs["messages"].append({"role": "user", "content": req.user})

    response = await client.messages.create(**kwargs)

    # Extract text from response
    content = ""
    for block in response.content:
        if hasattr(block, "text"):
            content += block.text

    return content
