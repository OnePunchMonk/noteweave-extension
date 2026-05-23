"""ReconnectingWSClient — full parity with the extension's AgentClient.ts.

WS drops are transport blips, never state changes. Outbound messages are
queued; the server replays buffered inbound messages by last_index on
reconnect. Client-side tools execute locally and the observation goes
back over the same WS.

URL: {ws_scheme}://{host}/ws/{session_id}?token=…&last_index=…&instance_id=…&host_app=cli
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import quote

import websockets
from websockets.exceptions import ConnectionClosed

from . import config
from .tools import ToolExecutor
from .workspace import scan as scan_workspace

log = logging.getLogger("noteweave.ws")

# Backoff schedules — match extension (AgentClient.ts:46-47)
RECONNECT_ACTIVE_MS = [500, 1000, 2000, 4000, 8000, 8000, 8000]
RECONNECT_IDLE_MS = [2000, 5000, 10000, 30000, 60000, 60000]
DISCONNECT_NOTIFY_THRESHOLD = 4

BUFFERED_TYPES = {
    "agent_switch", "thought", "action", "stream", "done", "error",
    "user_message", "draft_section", "tool_call", "tool_result",
    "quota_exceeded", "paper_progress", "context_usage",
}

MessageHandler = Callable[[dict], Awaitable[None]]


class WSClient:
    def __init__(
        self,
        *,
        server_url: str,
        token: str,
        workspace: str,
        session_id: str,
        on_message: MessageHandler,
    ):
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.workspace = workspace
        self.session_id = session_id
        self.instance_id = config.instance_id()
        self.on_message = on_message
        self.tools = ToolExecutor(workspace)

        self._ws: Optional[Any] = None
        self._destroyed = False
        self._connecting = False
        self._reconnect_attempt = 0
        self._pipeline_active = False
        self._last_msg_index = 0
        self._pending_outbound: list[dict] = []
        self._is_restoring = False
        self._reader_task: Optional[asyncio.Task] = None
        self._reconnect_task: Optional[asyncio.Task] = None

    # ── public ──
    @property
    def is_pipeline_active(self) -> bool:
        return self._pipeline_active

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not getattr(self._ws, "closed", True)

    def update_session_id(self, sid: str) -> None:
        if sid:
            self.session_id = sid

    async def connect(self) -> bool:
        if self._connecting:
            # busy wait briefly for the in-flight connect
            for _ in range(50):
                await asyncio.sleep(0.1)
                if self.is_connected:
                    return True
            return self.is_connected
        if self.is_connected:
            return True
        self._connecting = True
        try:
            return await self._do_connect()
        finally:
            self._connecting = False

    async def _do_connect(self) -> bool:
        ws_scheme = "wss" if self.server_url.startswith("https") else "ws"
        host = self.server_url.split("://", 1)[1]
        url = (
            f"{ws_scheme}://{host}/ws/{self.session_id}"
            f"?token={quote(self.token, safe='')}"
            f"&last_index={self._last_msg_index}"
            f"&instance_id={quote(self.instance_id, safe='')}"
            f"&host_app=cli"
        )
        try:
            self._ws = await asyncio.wait_for(
                websockets.connect(url, max_size=64 * 1024 * 1024, ping_interval=None),
                timeout=10.0,
            )
        except (asyncio.TimeoutError, OSError, ConnectionClosed) as e:
            log.warning("connect failed: %s", e)
            await self._schedule_reconnect()
            return False

        log.info("connected session=%s last_index=%d", self.session_id, self._last_msg_index)
        self._reconnect_attempt = 0
        await self.on_message({"type": "ws_status", "state": "connected"})

        # flush queued outbound
        if self._pending_outbound:
            log.info("flushing %d queued messages", len(self._pending_outbound))
            for m in self._pending_outbound:
                try:
                    await self._ws.send(json.dumps(m))
                except ConnectionClosed:
                    break
            self._pending_outbound.clear()

        self._reader_task = asyncio.create_task(self._reader_loop())
        return True

    async def _reader_loop(self) -> None:
        ws = self._ws
        assert ws is not None
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                try:
                    await self._handle(msg)
                except Exception as e:  # pragma: no cover
                    log.exception("handler failed: %s", e)
        except ConnectionClosed as e:
            log.warning("ws closed: code=%s reason=%s", e.code, e.reason)
            if self._destroyed:
                return
            if e.code == 4001:
                await self.on_message({"type": "auth_expired"})
                return
            if e.code == 4002:
                await self.on_message({"type": "ws_status", "state": "disconnected"})
                return
            await self._schedule_reconnect()
        finally:
            self._ws = None

    async def _schedule_reconnect(self) -> None:
        if self._destroyed:
            return
        delays = RECONNECT_ACTIVE_MS if self._pipeline_active else RECONNECT_IDLE_MS
        idx = min(self._reconnect_attempt, len(delays) - 1)
        delay = delays[idx] / 1000.0
        self._reconnect_attempt += 1
        log.info("scheduling reconnect in %.1fs (attempt %d, pipeline=%s)",
                 delay, self._reconnect_attempt, self._pipeline_active)
        if self._reconnect_attempt >= DISCONNECT_NOTIFY_THRESHOLD:
            await self.on_message({"type": "ws_status", "state": "reconnecting"})

        async def _later():
            await asyncio.sleep(delay)
            await self.connect()

        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = asyncio.create_task(_later())

    async def send(self, msg: dict) -> None:
        if self.is_connected:
            try:
                await self._ws.send(json.dumps(msg))
                return
            except ConnectionClosed:
                pass
        self._pending_outbound.append(msg)
        log.debug("queued msg type=%s (pending=%d)", msg.get("type"), len(self._pending_outbound))

    async def run_pipeline(
        self,
        message: str,
        *,
        interject: bool = False,
        model_overrides: Optional[dict] = None,
    ) -> None:
        if not self.is_connected:
            ok = await self.connect()
            if not ok:
                await self.on_message({"type": "error", "message": "Failed to connect to server."})
                return
        summary = scan_workspace(self.workspace)
        await self.send({"type": "workspace_path", "path": self.workspace, "workspace_summary": summary})
        payload: dict = {"type": "message", "text": message, "interject": bool(interject)}
        if model_overrides:
            payload["model_overrides"] = model_overrides
        await self.send(payload)
        if not interject:
            self._pipeline_active = True

    async def send_user_answer(self, text: str) -> None:
        await self.send({"type": "user_answer", "text": text})

    async def send_mode_change(self, mode: str) -> None:
        await self.send({"type": "mode_change", "mode": mode})

    async def send_tool_approval(self, *, approved: bool, tool: str, remember: bool = False, reason: str = "") -> None:
        await self.send({
            "type": "tool_approval",
            "approved": approved,
            "tool": tool,
            "remember": bool(remember),
            "reason": reason or "",
        })

    async def send_stop(self) -> None:
        await self.send({"type": "stop"})
        self._pipeline_active = False

    async def send_compact(self) -> None:
        await self.send({"type": "compact"})

    async def send_approval(self, decision: str) -> None:
        await self.send({"type": "approval", "decision": decision})

    async def switch_session(self, new_sid: str) -> None:
        log.info("switch_session: %s → %s", self.session_id, new_sid)
        self.session_id = new_sid
        self._last_msg_index = 0
        self._pipeline_active = False
        self._pending_outbound.clear()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        await self.connect()

    async def close(self) -> None:
        self._destroyed = True
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass

    # ═══════════════════════════════════════════════════════════════
    # Inbound dispatch — matches AgentClient._handleMessage
    # ═══════════════════════════════════════════════════════════════

    async def _handle(self, msg: dict) -> None:
        t = msg.get("type")

        if t == "ping":
            await self.send({"type": "pong"})
            return

        if t == "reconnected":
            log.info("server replayed=%s", msg.get("replayed"))
            return

        if t == "restore_start":
            self._is_restoring = True
            await self.on_message(msg)
            return
        if t == "restore_end":
            self._is_restoring = False
            await self.on_message(msg)
            return

        if t == "idle_timeout":
            self._pipeline_active = False
            await self.on_message(msg)
            return

        if t == "session_snapshot":
            self._pipeline_active = bool(msg.get("pipeline_active"))
            pending = msg.get("pending_input") or {}
            if pending.get("kind") == "client_tool" and pending.get("tool"):
                synth = {
                    "type": "action",
                    "agent": pending.get("agent") or "system",
                    "tool": pending["tool"],
                    "args": pending.get("args") or {},
                    "_synthetic": True,
                }
                await self._handle(synth)
            elif pending.get("kind") == "permission_request" and pending.get("tool"):
                await self.on_message({
                    "type": "permission_request",
                    "agent": pending.get("agent") or "agent",
                    "tool": pending["tool"],
                    "args": pending.get("args") or {},
                    "summary": f"Agent wants to call {pending['tool']}.",
                })
            await self.on_message(msg)
            return

        # buffered-index tracking
        if t in BUFFERED_TYPES and not msg.get("_synthetic"):
            self._last_msg_index += 1

        if t == "action":
            await self._handle_action(msg)
            return

        if t in ("done", "error"):
            self._pipeline_active = False

        await self.on_message(msg)

    async def _handle_action(self, msg: dict) -> None:
        tool = msg.get("tool") or ""
        args = msg.get("args") or {}
        silent = bool(msg.get("silent"))
        agent = msg.get("agent") or "agent"

        async def ui(m: dict) -> None:
            if not silent:
                await self.on_message(m)

        # During replay just show, don't execute.
        if self._is_restoring:
            if tool == "ask_user":
                await self.on_message(msg)
                return
            await self.on_message({
                "type": "tool_call",
                "agent": agent,
                "tool": tool,
                "args": json.dumps(args) if not isinstance(args, str) else args,
            })
            return

        if tool == "ask_user":
            await self.on_message(msg)
            return

        # Tool announcement card
        await ui({
            "type": "tool_call",
            "agent": agent,
            "tool": tool,
            "args": json.dumps(args) if not isinstance(args, str) else args,
        })

        try:
            observation, preview = await self.tools.execute(tool, args)
        except Exception as e:  # pragma: no cover
            log.exception("tool %s failed", tool)
            observation = f"Error: {e}"
            preview = observation

        await self.send({"type": "observation", "tool": tool, "result": observation})
        await ui({"type": "tool_result", "tool": tool, "result": preview})
