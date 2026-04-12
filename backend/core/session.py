"""
core/session.py — Redis-backed session state.

Two implementations sharing the same interface:
  - RedisSession:     sync Redis, used inside RQ workers
  - WebSocketBridge:  async Redis, bridges WebSocket ↔ Redis in the web process
"""
from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod

from fastapi import WebSocket
from core.session_store import (
    AsyncSessionStore,
    CLIENT_SIDE_TOOLS,
    SyncSessionStore,
    answer_queue_key,
    obs_queue_key,
)


# ── Abstract interface (what agents call) ─────────────────────────────────────

class BaseSession(ABC):
    session_id: str
    user: dict
    workspace_path: str
    workspace_summary: str
    state: dict

    @abstractmethod
    async def send(self, msg: dict) -> None: ...

    @abstractmethod
    async def send_agent_switch(self, agent: str, description: str) -> None: ...

    @abstractmethod
    async def send_thought(self, agent: str, text: str) -> None: ...

    @abstractmethod
    async def send_action(self, agent: str, tool: str, args: dict) -> None: ...

    @abstractmethod
    async def send_stream(self, agent: str, text: str) -> None: ...

    @abstractmethod
    async def send_done(self, message: str = "Research complete.") -> None: ...

    @abstractmethod
    async def send_error(self, message: str) -> None: ...

    @abstractmethod
    async def wait_observation(self, tool: str, timeout: float = 0) -> str: ...

    @abstractmethod
    async def wait_user_answer(self, timeout: float = 0) -> str: ...

    async def route_client_message(self, msg: dict) -> None:
        """Default routing — subclasses may override."""
        pass


# ── Default pipeline state ────────────────────────────────────────────────────

def _default_state() -> dict:
    return {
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


# ── RedisSession (sync — for RQ workers) ─────────────────────────────────────

class RedisSession(BaseSession):
    """Used by RQ worker processes. All Redis ops are sync (blocking is fine)."""

    def __init__(self, session_id: str, user: dict) -> None:
        from core.redis_client import get_redis_sync

        self.session_id = session_id
        self.user = user
        self.workspace_path = ""
        self.workspace_summary = ""
        self.state = _default_state()
        self._r = get_redis_sync()
        self.store = SyncSessionStore(self._r, session_id)

        # Restore state from Redis if it exists
        self.state.update(self.store.load_pipeline_state())

        meta = self.store.load_state_meta()
        if meta:
            self.workspace_path = meta.get("workspace_path", "")
            self.workspace_summary = meta.get("workspace_summary", "")

    def _publish(self, msg: dict) -> None:
        self.store.append_event(msg, publish_live=True)

    def save_state(self) -> None:
        """Persist pipeline state back to Redis."""
        self.store.save_pipeline_state(self.state)

    # ── Send (publish to channel — web process relays to WS) ──

    async def send(self, msg: dict) -> None:
        self._publish(msg)

    async def send_agent_switch(self, agent: str, description: str) -> None:
        self.store.update_runtime(status="running", current_agent=agent)
        self._publish({"type": "agent_switch", "agent": agent, "description": description})

    async def send_thought(self, agent: str, text: str) -> None:
        self.store.update_runtime(status="running", current_agent=agent)
        self._publish({"type": "thought", "agent": agent, "text": text})

    async def send_action(self, agent: str, tool: str, args: dict) -> None:
        if tool == "ask_user":
            self.store.update_runtime(status="waiting_input", current_agent=agent)
            self.store.set_pending(kind="ask_user", question=args.get("question", ""), tool=tool, agent=agent, args=args)
        elif tool in CLIENT_SIDE_TOOLS:
            self.store.update_runtime(status="waiting_tool", current_agent=agent)
            self.store.set_pending(kind="client_tool", tool=tool, agent=agent, args=args)
        else:
            self.store.update_runtime(status="running", current_agent=agent)
            self.store.clear_pending()
        self._publish({"type": "action", "agent": agent, "tool": tool, "args": args})

    async def send_stream(self, agent: str, text: str) -> None:
        self.store.update_runtime(status="running", current_agent=agent)
        self._publish({"type": "stream", "agent": agent, "text": text})

    async def send_done(self, message: str = "Research complete.") -> None:
        self.store.update_runtime(status="done", current_agent="", last_error="")
        self.store.clear_pending()
        self._publish({"type": "done", "message": message})
        self.save_state()

    async def send_error(self, message: str) -> None:
        self.store.update_runtime(status="error", last_error=message)
        self.store.clear_pending()
        self._publish({"type": "error", "message": message})

    # ── Receive (block on Redis list — reliable, no missed messages) ──

    def _is_client_connected(self) -> bool:
        """Check if a websocket client is currently connected for this session."""
        return self.store.is_client_connected()

    async def wait_observation(self, tool: str, timeout: float = 0) -> str:
        # Default to 5 minute timeout to prevent infinite blocking on disconnect
        t = int(timeout) if timeout > 0 else 300
        total_waited = 0
        check_interval = min(30, t)  # Check session active every 30s
        
        while total_waited < t:
            # Stop waiting if the websocket client disconnected.
            if not self._is_client_connected():
                raise asyncio.CancelledError("Session disconnected")
            
            result = self._r.brpop(obs_queue_key(self.session_id), timeout=check_interval)
            if result is not None:
                return result[1]  # (key, value) tuple
            total_waited += check_interval
        
        return ""  # Timeout

    async def wait_user_answer(self, timeout: float = 0) -> str:
        # Default to 5 minute timeout to prevent infinite blocking on disconnect
        t = int(timeout) if timeout > 0 else 300
        total_waited = 0
        check_interval = min(30, t)  # Check session active every 30s
        
        while total_waited < t:
            # Stop waiting if the websocket client disconnected.
            if not self._is_client_connected():
                raise asyncio.CancelledError("Session disconnected")
            
            result = self._r.brpop(answer_queue_key(self.session_id), timeout=check_interval)
            if result is not None:
                return result[1]  # (key, value) tuple
            total_waited += check_interval
        
        return ""  # Timeout


# ── WebSocketBridge (async — for FastAPI web process) ─────────────────────────

class WebSocketBridge(BaseSession):
    """
    Bridges a WebSocket connection ↔ Redis.

    - Subscribes to channel:session:{sid} and forwards to the WebSocket.
    - Receives from WebSocket and pushes to Redis queues.
    - Agents DON'T run in this process — they run in RQ workers.
    """

    def __init__(self, ws: WebSocket, session_id: str, user: dict) -> None:
        self.ws = ws
        self.session_id = session_id
        self.user = user
        self.workspace_path = ""
        self.workspace_summary = ""
        self.state = _default_state()
        self._redis = None  # set in start()
        self.store: AsyncSessionStore | None = None

    async def _get_redis(self):
        if self._redis is None:
            from core.redis_client import get_redis
            self._redis = await get_redis()
            self.store = AsyncSessionStore(self._redis, self.session_id)
        return self._redis

    async def init_redis_state(self) -> None:
        """Store session metadata in Redis so workers can read it."""
        await self._get_redis()
        assert self.store is not None
        await self.store.initialize_session(self.user, self.workspace_path, self.workspace_summary)

    async def record_user_message(self, text: str, *, source: str = "message") -> None:
        await self._get_redis()
        assert self.store is not None
        await self.store.append_user_message(text, source)

    async def get_snapshot(self) -> dict:
        await self._get_redis()
        assert self.store is not None
        return await self.store.get_snapshot()

    async def replay_missed(self, last_index: int = 0) -> int:
        """Replay buffered messages the client missed after a disconnect.

        Args:
            last_index: the client's last received message index (0-based).
        Returns:
            new index (total messages sent so far).
        """
        await self._get_redis()
        assert self.store is not None
        return await self.store.replay_history(self.ws, last_index)

    async def relay_from_redis(self) -> None:
        """Subscribe to worker messages and forward to WebSocket. Runs as a task."""
        r = await self._get_redis()
        pubsub = r.pubsub()
        await pubsub.subscribe(f"channel:session:{self.session_id}")
        try:
            async for msg in pubsub.listen():
                if msg["type"] != "message":
                    continue
                await self.ws.send_text(msg["data"])
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.unsubscribe(f"channel:session:{self.session_id}")
            await pubsub.aclose()

    async def heartbeat(self, interval: int = 20) -> None:
        """Send periodic pings to keep the WebSocket alive through Railway's proxy."""
        try:
            while True:
                await asyncio.sleep(interval)
                await self.ws.send_text('{"type":"ping"}')
        except (asyncio.CancelledError, Exception):
            pass

    async def route_client_message(self, msg: dict) -> None:
        """Route incoming WS messages to the appropriate Redis queue."""
        await self._get_redis()
        t = msg.get("type")

        if t == "workspace_path":
            self.workspace_path = msg.get("path", "")
            self.workspace_summary = msg.get("workspace_summary", "")
            assert self.store is not None
            await self.store.set_workspace_meta(self.workspace_path, self.workspace_summary)

        elif t == "workspace_scan":
            self.workspace_summary = msg.get("summary", "")
            assert self.store is not None
            await self.store.set_workspace_meta(workspace_summary=self.workspace_summary)

        elif t == "observation":
            result = msg.get("result", "")
            assert self.store is not None
            await self.store.push_observation(result)

        elif t == "message":
            text = msg.get("text", "")
            assert self.store is not None
            await self.store.push_answer(text)

        elif t == "user_answer":
            # User answered an ask_user question from an agent
            text = msg.get("text", "")
            assert self.store is not None
            await self.store.push_answer(text)

        elif t == "approval":
            decision = msg.get("decision", "approve")
            assert self.store is not None
            await self.store.push_answer(decision)

    async def cleanup(self, full: bool = False) -> None:
        """Clean up on disconnect.

        Args:
            full: if True, delete everything (pipeline done). If False (disconnect
                  mid-pipeline), keep msg_buffer + pipeline_state for reconnect.
        """
        await self._get_redis()
        assert self.store is not None
        await self.store.disconnect_client(full=full)
        # On non-full cleanup (disconnect), we keep everything for reconnect

    # ── These are NOT used in the web process (agents run in workers) ──
    # But we implement them for interface completeness.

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

    async def wait_observation(self, tool: str, timeout: float = 0) -> str:
        raise NotImplementedError("Observations are handled via Redis queues in workers")

    async def wait_user_answer(self, timeout: float = 0) -> str:
        raise NotImplementedError("User answers are handled via Redis queues in workers")
