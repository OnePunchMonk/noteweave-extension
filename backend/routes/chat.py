"""
routes/chat.py — General LLM chat endpoint.

POST /chat — sends prompt to LLM, returns streamed response via SSE.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from routes._deps import require_auth
from schemas.chat import ChatRequest
from services.llm.client import LLM
from utils.llm_utils import GENERAL_MODEL

router = APIRouter(tags=["chat"])


@router.post("/chat")
async def chat_endpoint(req: ChatRequest, user: dict = Depends(require_auth)):
    """Streaming chat response via SSE."""

    # Bridge LLM.stream's callback-driven streaming to FastAPI's
    # generator-driven SSE response. The stream() call pushes deltas into
    # an asyncio.Queue; the generator yields them as SSE events.
    queue: asyncio.Queue = asyncio.Queue()
    sentinel = object()

    async def _on_chunk(delta: str) -> None:
        await queue.put(delta)

    async def _drive_llm() -> None:
        try:
            await LLM(GENERAL_MODEL).stream(
                system=req.system or "",
                user=req.message,
                history=list(req.history or []),
                on_chunk=_on_chunk,
                label="chat.endpoint",
            )
        finally:
            await queue.put(sentinel)

    async def generate():
        task = asyncio.create_task(_drive_llm())
        try:
            while True:
                item = await queue.get()
                if item is sentinel:
                    break
                yield f"data: {item}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(generate(), media_type="text/event-stream")
