"""
routes/websocket.py — WebSocket endpoint backed by Redis + RQ.

Supports reconnection for long-running pipelines (10-20h):
  - Worker runs independently, publishes to Redis
  - All messages buffered in Redis list (msg_buffer)
  - On reconnect, client sends last_index → server replays missed messages
  - Heartbeat pings every 20s to keep connection alive through Railway's proxy

Protocol:
  Client → Server:
    {type: "message", text: "..."}
    {type: "reconnect", last_index: 42}       ← resume after disconnect
    {type: "observation", tool: "...", result: {...}}
    {type: "approval", decision: "approve"|"cycle"}
    {type: "workspace_path", path: "..."}
    {type: "stop"}
    {type: "pong"}                             ← response to server ping

  Server → Client:
    {type: "agent_switch", agent: "...", description: "..."}
    {type: "thought", agent: "...", text: "..."}
    {type: "action", agent: "...", tool: "...", args: {...}}
    {type: "stream", agent: "...", text: "..."}
    {type: "done", message: "..."}
    {type: "error", message: "..."}
    {type: "ping"}                             ← heartbeat every 20s
    {type: "reconnected", replayed: N}         ← after reconnect replay
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query

from redis import Redis
from rq import Queue
from rq.job import Job

from core.auth import verify_token, AuthError
from core.config import get_settings
from core.session import WebSocketBridge

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_rq_queue() -> Queue:
    conn = Redis.from_url(get_settings().redis_url)
    return Queue("noteweave", connection=conn)


async def _is_pipeline_active(bridge: WebSocketBridge) -> bool:
    """Check if a worker is currently running a pipeline for this session."""
    await bridge._get_redis()
    assert bridge.store is not None
    return await bridge.store.is_pipeline_active()


async def _has_buffered_history(bridge: WebSocketBridge) -> bool:
    """Check whether this session already has buffered history to replay."""
    await bridge._get_redis()
    assert bridge.store is not None
    return await bridge.store.has_buffered_history()


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(""),
    last_index: int = Query(0),
    instance_id: str = Query(""),
) -> None:
    requested_session_id = session_id

    # Verify auth
    try:
        user = await verify_token(token)
    except AuthError as e:
        logger.warning("WebSocket auth failed for session %s: %s", session_id, e)
        await websocket.close(code=4001, reason="Unauthorized")
        return

    resolved_session_id = requested_session_id
    if instance_id:
        probe_bridge = WebSocketBridge(ws=websocket, session_id=requested_session_id, user=user)
        await probe_bridge._get_redis()
        assert probe_bridge.store is not None
        if requested_session_id == "current":
            mapped_session_id = await probe_bridge.store.resolve_instance_session(user.get("user_id", ""), instance_id)
            if mapped_session_id:
                resolved_session_id = mapped_session_id
            else:
                resolved_session_id = f"ext_{int(time.time() * 1000)}"

    await websocket.accept()

    bridge = WebSocketBridge(ws=websocket, session_id=resolved_session_id, user=user)
    await bridge.init_redis_state()
    if instance_id:
        await bridge._get_redis()
        assert bridge.store is not None
        await bridge.store.bind_instance(user.get("user_id", ""), instance_id)

    # On reconnect, replay only the missed suffix. On a restored session with
    # last_index=0, replay the full buffered history so a fresh webview can be rebuilt.
    has_buffered_history = await _has_buffered_history(bridge)
    replay_from = last_index if last_index > 0 else (0 if has_buffered_history else None)
    if replay_from is not None:
        if replay_from == 0:
            await bridge.send({"type": "restore_start"})
        new_index = await bridge.replay_missed(replay_from)
        replayed = new_index - replay_from
        if replay_from == 0:
            await bridge.send({"type": "restore_end"})
        await bridge.send({"type": "reconnected", "replayed": replayed})

    snapshot = await bridge.get_snapshot()
    await bridge.send(snapshot)

    # Start background tasks: Redis relay + heartbeat
    relay_task = asyncio.create_task(bridge.relay_from_redis())
    heartbeat_task = asyncio.create_task(bridge.heartbeat(interval=20))

    current_job_id: str | None = None

    # Check if there's already an active pipeline (reconnect scenario)
    if await _is_pipeline_active(bridge):
        # Pipeline is still running in a worker — just relay
        await bridge._get_redis()
        assert bridge.store is not None
        active_job = await bridge.store.get_active_job_id()
        if active_job:
            current_job_id = active_job

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            t = msg.get("type")

            if t in ("pong", "ping"):
                continue

            elif t == "stop":
                if current_job_id:
                    try:
                        q = _get_rq_queue()
                        job = Job.fetch(current_job_id, connection=q.connection)
                        job.cancel()
                    except Exception:
                        pass
                    current_job_id = None
                await bridge.send_stream("system", "Pipeline stopped by user.")
                await bridge.send_done("Stopped.")

            elif t == "reconnect":
                # Client explicitly requesting replay from a specific index
                idx = msg.get("last_index", 0)
                if idx == 0:
                    await bridge.send({"type": "restore_start"})
                new_idx = await bridge.replay_missed(idx)
                if idx == 0:
                    await bridge.send({"type": "restore_end"})
                await bridge.send({"type": "reconnected", "replayed": new_idx - idx})
                snapshot = await bridge.get_snapshot()
                await bridge.send(snapshot)

            elif t == "message":
                text = msg.get("text", "")
                await _is_pipeline_active(bridge)
                await bridge.record_user_message(text, source="message")

                # Always start a new job for 'message' type (even if pipeline active)
                # User answers to ask_user come via 'user_answer' type instead
                q = _get_rq_queue()

                if current_job_id:
                    try:
                        old_job = Job.fetch(current_job_id, connection=q.connection)
                        old_job.cancel()
                    except Exception:
                        pass

                # Set active flag BEFORE enqueuing to avoid race condition
                # where second message arrives before worker starts
                r = await bridge._get_redis()
                await r.set(f"session:{resolved_session_id}:active", "1", ex=86400)

                job = q.enqueue(
                    "jobs.pipeline_job.run_pipeline_job",
                    resolved_session_id,
                    text,
                    user,
                    job_timeout="24h",
                )
                current_job_id = job.id

                # Store job ID in Redis so reconnects can find it
                assert bridge.store is not None
                await bridge.store.set_job_queued(job.id)

            elif t == "user_answer":
                # Explicit answer to ask_user prompt - route to worker's queue
                await bridge.record_user_message(msg.get("text", ""), source="user_answer")
                await bridge.route_client_message({"type": "message", "text": msg.get("text", "")})

            else:
                await bridge.route_client_message(msg)

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("WebSocket error for session %s", resolved_session_id)
    finally:
        relay_task.cancel()
        heartbeat_task.cancel()
        try:
            await asyncio.gather(relay_task, heartbeat_task, return_exceptions=True)
        except Exception:
            pass
        try:
            await bridge.cleanup(full=False)
        except Exception:
            pass

        # Don't do full cleanup — keep state for reconnect
        # Worker keeps running, messages keep buffering
        await bridge.cleanup(full=False)
