"""
routes/websocket.py — WebSocket endpoint for the ReACT agent pipeline.

Protocol:
  Client → Server:
    {type: "message", text: "..."}
    {type: "observation", tool: "run_code", result: {stdout, stderr, exit_code}}
    {type: "observation", tool: "read_file", result: {content}}
    {type: "observation", tool: "write_file", result: {success: true}}
    {type: "approval", decision: "approve"|"cycle"}
    {type: "workspace_path", path: "..."}

  Server → Client:
    {type: "agent_switch", agent: "...", description: "..."}
    {type: "thought", agent: "...", text: "..."}
    {type: "action", agent: "...", tool: "...", args: {...}}
    {type: "stream", agent: "...", text: "..."}
    {type: "draft_section", section_key: "...", section_title: "...", content: "..."}
    {type: "done", message: "..."}
    {type: "error", message: "..."}
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query

from core.auth import verify_token, AuthError
from core.session import Session, sessions
from services.pipeline import run_pipeline

router = APIRouter()


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str, token: str = Query("")) -> None:
    # Verify auth
    try:
        user = verify_token(token)
    except AuthError:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    await websocket.accept()

    session = Session(ws=websocket, session_id=session_id, user=user)
    sessions[session_id] = session
    pipeline_task: asyncio.Task | None = None

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            t = msg.get("type")

            if t == "stop":
                # Cancel running pipeline
                if pipeline_task and not pipeline_task.done():
                    pipeline_task.cancel()
                    pipeline_task = None
                    await session.send_stream("system", "Pipeline stopped by user.")
                    await session.send_done("Stopped.")

            elif t == "message":
                text = msg.get("text", "")
                has_direct = text.startswith("[DIRECT:")

                if has_direct:
                    # Explicit agent routing — always start a new pipeline
                    # Cancel any existing pipeline first
                    if pipeline_task and not pipeline_task.done():
                        pipeline_task.cancel()
                        try:
                            await pipeline_task
                        except (asyncio.CancelledError, Exception):
                            pass
                    pipeline_task = asyncio.create_task(run_pipeline(session, text))

                elif pipeline_task and not pipeline_task.done():
                    # Pipeline is running + auto mode → route as user answer
                    await session.route_client_message(msg)

                else:
                    # No pipeline running + auto mode → start new pipeline
                    pipeline_task = asyncio.create_task(run_pipeline(session, text))

            else:
                # All other messages (observation, approval, workspace_path)
                await session.route_client_message(msg)

    except WebSocketDisconnect:
        pass
    finally:
        if pipeline_task and not pipeline_task.done():
            pipeline_task.cancel()
        sessions.pop(session_id, None)
