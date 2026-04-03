"""
routes/chat.py — General LLM chat endpoint.

POST /chat — sends prompt to LLM, returns streamed response via SSE.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from routes._deps import require_auth
from utils.llm_utils import _resolve_key, _async_openai_client, GENERAL_MODEL

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []
    system: str = ""


@router.post("/chat")
async def chat_endpoint(req: ChatRequest, user: dict = Depends(require_auth)):
    """Streaming chat response via SSE."""
    api_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")
    client = _async_openai_client(api_key)

    messages: list[dict] = []
    if req.system:
        messages.append({"role": "system", "content": req.system})
    messages.extend(req.history)
    messages.append({"role": "user", "content": req.message})

    async def generate():
        stream = await client.chat.completions.create(
            model=GENERAL_MODEL,
            messages=messages,
            temperature=0.7,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content or ""
            if delta:
                yield f"data: {delta}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
