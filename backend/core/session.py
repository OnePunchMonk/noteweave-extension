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

        # Restore state from Redis if it exists
        saved = self._r.get(f"session:{session_id}:pipeline_state")
        if saved:
            self.state.update(json.loads(saved))

        meta = self._r.hgetall(f"session:{session_id}:state")
        if meta:
            self.workspace_path = meta.get("workspace_path", "")
            self.workspace_summary = meta.get("workspace_summary", "")

    def _publish(self, msg: dict) -> None:
        payload = json.dumps(msg)
        pipe = self._r.pipeline()
        # Publish for live subscribers
        pipe.publish(f"channel:session:{self.session_id}", payload)
        # Buffer for reconnecting clients (capped at 5000 messages, 24h TTL)
        buf_key = f"session:{self.session_id}:msg_buffer"
        pipe.rpush(buf_key, payload)
        pipe.ltrim(buf_key, -5000, -1)
        pipe.expire(buf_key, 86400)
        pipe.execute()

    def save_state(self) -> None:
        """Persist pipeline state back to Redis."""
        self._r.set(
            f"session:{self.session_id}:pipeline_state",
            json.dumps(self.state),
            ex=86400,  # 24h TTL (long pipelines)
        )

    # ── Send (publish to channel — web process relays to WS) ──

    async def send(self, msg: dict) -> None:
        self._publish(msg)

    async def send_agent_switch(self, agent: str, description: str) -> None:
        self._publish({"type": "agent_switch", "agent": agent, "description": description})

    async def send_thought(self, agent: str, text: str) -> None:
        self._publish({"type": "thought", "agent": agent, "text": text})

    async def send_action(self, agent: str, tool: str, args: dict) -> None:
        self._publish({"type": "action", "agent": agent, "tool": tool, "args": args})

    async def send_stream(self, agent: str, text: str) -> None:
        self._publish({"type": "stream", "agent": agent, "text": text})

    async def send_done(self, message: str = "Research complete.") -> None:
        self._publish({"type": "done", "message": message})
        self.save_state()

    async def send_error(self, message: str) -> None:
        self._publish({"type": "error", "message": message})

    # ── Receive (block on Redis list — reliable, no missed messages) ──

    async def wait_observation(self, tool: str, timeout: float = 0) -> str:
        t = int(timeout) if timeout > 0 else 0
        result = self._r.brpop(f"session:{self.session_id}:obs_queue", timeout=t)
        if result is None:
            return ""
        return result[1]  # (key, value) tuple

    async def wait_user_answer(self, timeout: float = 0) -> str:
        t = int(timeout) if timeout > 0 else 0
        result = self._r.brpop(f"session:{self.session_id}:answer_queue", timeout=t)
        if result is None:
            return ""
        return result[1]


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

    async def _get_redis(self):
        if self._redis is None:
            from core.redis_client import get_redis
            self._redis = await get_redis()
        return self._redis

    async def init_redis_state(self) -> None:
        """Store session metadata in Redis so workers can read it."""
        r = await self._get_redis()
        await r.hset(f"session:{self.session_id}:state", mapping={
            "user_id": self.user.get("user_id", ""),
            "email": self.user.get("email", ""),
            "plan": self.user.get("plan", "free"),
            "workspace_path": self.workspace_path,
            "workspace_summary": self.workspace_summary,
        })
        await r.expire(f"session:{self.session_id}:state", 86400)

    async def replay_missed(self, last_index: int = 0) -> int:
        """Replay buffered messages the client missed after a disconnect.

        Args:
            last_index: the client's last received message index (0-based).
        Returns:
            new index (total messages sent so far).
        """
        r = await self._get_redis()
        buf_key = f"session:{self.session_id}:msg_buffer"
        messages = await r.lrange(buf_key, last_index, -1)
        for msg in messages:
            await self.ws.send_text(msg)
        return last_index + len(messages)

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
        r = await self._get_redis()
        t = msg.get("type")

        if t == "workspace_path":
            self.workspace_path = msg.get("path", "")
            self.workspace_summary = msg.get("workspace_summary", "")
            await r.hset(f"session:{self.session_id}:state", mapping={
                "workspace_path": self.workspace_path,
                "workspace_summary": self.workspace_summary,
            })

        elif t == "workspace_scan":
            self.workspace_summary = msg.get("summary", "")
            await r.hset(f"session:{self.session_id}:state", mapping={
                "workspace_summary": self.workspace_summary,
            })

        elif t == "observation":
            result = msg.get("result", "")
            if isinstance(result, dict):
                result = json.dumps(result)
            await r.lpush(f"session:{self.session_id}:obs_queue", result)

        elif t == "message":
            text = msg.get("text", "")
            await r.lpush(f"session:{self.session_id}:answer_queue", text)

        elif t == "approval":
            decision = msg.get("decision", "approve")
            await r.lpush(f"session:{self.session_id}:answer_queue", decision)

    async def cleanup(self, full: bool = False) -> None:
        """Clean up on disconnect.

        Args:
            full: if True, delete everything (pipeline done). If False (disconnect
                  mid-pipeline), keep msg_buffer + pipeline_state for reconnect.
        """
        r = await self._get_redis()
        if full:
            keys = [
                f"session:{self.session_id}:state",
                f"session:{self.session_id}:pipeline_state",
                f"session:{self.session_id}:obs_queue",
                f"session:{self.session_id}:answer_queue",
                f"session:{self.session_id}:active",
                f"session:{self.session_id}:msg_buffer",
            ]
            await r.delete(*keys)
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
