"""
core/session.py — Per-WebSocket connection state and async queues.

Each connected VSCode extension instance gets one ConnectionState.
Agents await on these queues to receive data from the extension
(execution results, user follow-ups, approval decisions).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from fastapi import WebSocket


@dataclass
class ConnectionState:
    ws: WebSocket
    session_id: str
    workspace_path: str = ""

    # Per-session API key overrides (populated by the 'keys' WS message).
    # Keys present here take precedence over the global .env config.
    # Only non-empty strings are stored (empty strings are ignored).
    user_keys: dict = field(default_factory=dict)

    # Agent behaviour mode set by the frontend ("auto" | "ask" | "plan")
    agent_mode: str = "auto"
    # Effort level set by the frontend ("low" | "medium" | "high")
    agent_effort: str = "medium"

    # Queues — messages arriving FROM the extension are routed here by the WS handler
    user_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    exec_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    approval_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    file_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    dataset_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    tool_approval_queue: asyncio.Queue = field(default_factory=asyncio.Queue)

    def __repr__(self) -> str:
        """Exclude user_keys from repr so API keys never appear in logs/tracebacks."""
        key_names = list(self.user_keys.keys()) if self.user_keys else []
        return (
            f"ConnectionState(session_id={self.session_id!r}, "
            f"workspace_path={self.workspace_path!r}, "
            f"user_keys=[{', '.join(key_names)}])"
        )

    # ── Send helpers ──────────────────────────────────────────────────────────

    async def send(self, msg: dict) -> None:
        await self.ws.send_text(json.dumps(msg))

    async def stream_text(self, agent: str, text: str) -> None:
        """Emit text in small chunks for streaming UI effect."""
        chunk_size = 30
        for i in range(0, len(text), chunk_size):
            await self.send({"type": "stream", "agent": agent, "text": text[i : i + chunk_size]})
            await asyncio.sleep(0)

    async def agent_banner(self, agent: str, description: str) -> None:
        await self.send({"type": "agent_switch", "agent": agent, "description": description})

    # ── Receive helpers ───────────────────────────────────────────────────────

    async def wait_user_message(self, timeout: float = 300.0) -> str:
        return await asyncio.wait_for(self.user_queue.get(), timeout=timeout)

    async def wait_exec_result(self, timeout: float = 300.0) -> dict:
        return await asyncio.wait_for(self.exec_queue.get(), timeout=timeout)

    async def wait_approval(self, timeout: float = 600.0) -> str:
        """Returns 'approve' or 'cycle'."""
        return await asyncio.wait_for(self.approval_queue.get(), timeout=timeout)

    async def wait_dataset_choice(self, timeout: float = 300.0) -> dict:
        """Returns the user's dataset choice: {choice, manual_id?, manual_source?}."""
        return await asyncio.wait_for(self.dataset_queue.get(), timeout=timeout)


# Global registry: session_id → ConnectionState
# Populated by the WebSocket route, read by agents.
registry: dict[str, ConnectionState] = {}
