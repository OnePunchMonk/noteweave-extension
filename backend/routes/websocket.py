"""
routes/websocket.py — WebSocket endpoint.

Message protocol:

  Extension → Backend:
    {type: "workspace_path",  path: "/abs/path/to/workspace"}
    {type: "keys",            anthropic_api_key: "sk-ant-...", openai_api_key: "sk-...", s2_api_key: "..."}
    {type: "message",         text: "user typed this"}
    {type: "exec_result",     stdout: "...", stderr: "...", exit_code: 0}
    {type: "approve"}
    {type: "cycle"}
    {type: "file_content",    path: "results.json", content: "...", encoding: "utf-8"|"base64"}

  Note: the "keys" message body is NEVER logged — values are stored in conn.user_keys only.

  Backend → Extension:
    {type: "agent_switch",   agent: "planner",     description: "..."}
    {type: "stream",         agent: "planner",     text: "partial text chunk"}
    {type: "write_file",     path: "run.py",       content: "..."}
    {type: "run_code",       command: "python run.py", cwd: "/workspace", iteration: 0}
    {type: "request_file",   path: "results.json"}
    {type: "request_plots"}
    {type: "draft_section",  section_key: "intro", section_title: "Introduction", content: "..."}
    {type: "review",         feedback: "...",      review_json: {...}, ask_continue: true}
    {type: "waiting_input"}
    {type: "done",           message: "Research session complete."}
    {type: "error",          message: "..."}
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core.session import registry, ConnectionState
from services.graph_runner import GraphRunner

router = APIRouter()


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str) -> None:
    await websocket.accept()

    conn = ConnectionState(ws=websocket, session_id=session_id)
    registry[session_id] = conn
    runner = GraphRunner(conn)

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            t = msg.get("type")

            if t == "workspace_path":
                conn.workspace_path = msg["path"]

            elif t == "init":
                # Frontend signals it's ready — start the supervisor immediately
                # so it can greet the user without waiting for a first message.
                if not runner.is_running():
                    runner.start("[SYSTEM: session_init]")

            elif t == "message":
                if not runner.is_running():
                    # Fallback: user typed before init was handled
                    runner.start(msg["text"])
                else:
                    # Follow-up during conversation
                    await conn.user_queue.put(msg["text"])

            elif t == "exec_result":
                await conn.exec_queue.put(msg)

            elif t in ("approve", "cycle"):
                await conn.approval_queue.put(t)

            elif t == "keys":
                # Per-session API key overrides (BYOK).
                # Store only non-empty values so a missing key falls back to global config.
                conn.user_keys = {
                    k: v for k, v in msg.items()
                    if k != "type" and isinstance(v, str) and v.strip()
                }

            elif t == "agent_mode":
                conn.agent_mode   = msg.get("mode",   "auto")
                conn.agent_effort = msg.get("effort", "medium")

            elif t == "tool_approval":
                await conn.tool_approval_queue.put(msg)

            elif t == "dataset_choice":
                await conn.dataset_queue.put(msg)

            elif t == "file_content":
                await conn.file_queue.put(msg)

    except WebSocketDisconnect:
        pass
    finally:
        runner.cancel()
        registry.pop(session_id, None)
