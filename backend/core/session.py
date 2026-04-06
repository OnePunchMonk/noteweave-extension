"""
core/session.py — WebSocket session state.

Each connected client (CLI/extension) gets one Session.
Handles bi-directional communication for the ReACT agent loop.
"""
from __future__ import annotations

import asyncio
import json

from fastapi import WebSocket

class Session:
    """Manages one client session over WebSocket."""

    def __init__(self, ws: WebSocket, session_id: str, user: dict) -> None:
        self.ws = ws
        self.session_id = session_id
        self.user = user  # {user_id, email, plan}
        self.workspace_path: str = ""
        self.workspace_summary: str = ""  # Client-provided workspace scan

        # Pipeline state (accumulated across agents)
        self.state: dict = {
            "requirements": "",
            "idea": {},
            "instructions_md": "",
            "papers": [],
            "experiment_results": {},
            "plots": [],
            "draft": "",
            "review": "",
            "cycle_count": 0,
        }

        # Queue for client responses (observations, user answers, approvals)
        self._observation_queue: asyncio.Queue = asyncio.Queue()
        self._user_answer_queue: asyncio.Queue = asyncio.Queue()

    # ── Send to client ────────────────────────────────────────────────────────

    async def send(self, msg: dict) -> None:
        await self.ws.send_text(json.dumps(msg))

    async def send_agent_switch(self, agent: str, description: str) -> None:
        await self.send({"type": "agent_switch", "agent": agent, "description": description})

    async def send_thought(self, agent: str, text: str) -> None:
        await self.send({"type": "thought", "agent": agent, "text": text})

    async def send_action(self, agent: str, tool: str, args: dict) -> None:
        await self.send({"type": "action", "agent": agent, "tool": tool, "args": args})

    async def send_stream(self, agent: str, text: str) -> None:
        await self.send({"type": "stream", "agent": agent, "text": text})

    async def send_done(self, message: str = "Research complete.") -> None:
        await self.send({"type": "done", "message": message})

    async def send_error(self, message: str) -> None:
        await self.send({"type": "error", "message": message})

    # ── Receive from client ───────────────────────────────────────────────────

    async def wait_observation(self, tool: str, timeout: float = 0) -> str:
        """Wait for the client to send back a tool observation. No timeout by default."""
        if timeout > 0:
            result = await asyncio.wait_for(self._observation_queue.get(), timeout=timeout)
        else:
            result = await self._observation_queue.get()
        return result

    async def wait_user_answer(self, timeout: float = 0) -> str:
        """Wait for the user to answer a question. No timeout by default."""
        if timeout > 0:
            result = await asyncio.wait_for(self._user_answer_queue.get(), timeout=timeout)
        else:
            result = await self._user_answer_queue.get()
        return result

    # ── Route incoming client messages ────────────────────────────────────────

    async def route_client_message(self, msg: dict) -> None:
        """Called by the WS handler when a message arrives from the client."""
        t = msg.get("type")

        if t == "workspace_path":
            self.workspace_path = msg.get("path", "")
            # Workspace context scan is optional — client can send it
            self.workspace_summary = msg.get("workspace_summary", "")

        elif t == "workspace_scan":
            # Client sends a workspace scan result
            self.workspace_summary = msg.get("summary", "")

        elif t == "observation":
            # Client completed a tool call (run_code, read_file, write_file)
            result = msg.get("result", "")
            if isinstance(result, dict):
                result = json.dumps(result)
            await self._observation_queue.put(result)

        elif t == "message":
            # User typed something (answer to ask_user, or new instruction)
            text = msg.get("text", "")
            await self._user_answer_queue.put(text)

        elif t == "approval":
            decision = msg.get("decision", "approve")
            await self._user_answer_queue.put(decision)


# Global registry
sessions: dict[str, Session] = {}
