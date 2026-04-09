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

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
from redis import Redis
from rq import Queue
from rq.job import Job

from core.auth import verify_token, AuthError
from core.config import get_settings
from core.session import WebSocketBridge

router = APIRouter()


def _get_rq_queue() -> Queue:
    conn = Redis.from_url(get_settings().redis_url)
    return Queue("noteweave", connection=conn)


async def _is_pipeline_active(bridge: WebSocketBridge) -> bool:
    """Check if a worker is currently running a pipeline for this session."""
    r = await bridge._get_redis()
    return await r.exists(f"session:{bridge.session_id}:active") > 0


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(""),
    last_index: int = Query(0),
) -> None:
    # Verify auth
    try:
        user = await verify_token(token)
    except AuthError:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    await websocket.accept()

    bridge = WebSocketBridge(ws=websocket, session_id=session_id, user=user)
    await bridge.init_redis_state()

    # If reconnecting, replay missed messages
    if last_index > 0:
        new_index = await bridge.replay_missed(last_index)
        await bridge.send({"type": "reconnected", "replayed": new_index - last_index})

    # Start background tasks: Redis relay + heartbeat
    relay_task = asyncio.create_task(bridge.relay_from_redis())
    heartbeat_task = asyncio.create_task(bridge.heartbeat(interval=20))

    current_job_id: str | None = None

    # Check if there's already an active pipeline (reconnect scenario)
    if await _is_pipeline_active(bridge):
        # Pipeline is still running in a worker — just relay
        r = await bridge._get_redis()
        active_job = await r.get(f"session:{session_id}:job_id")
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
                new_idx = await bridge.replay_missed(idx)
                await bridge.send({"type": "reconnected", "replayed": new_idx - idx})

            elif t == "message":
                text = msg.get("text", "")
                has_direct = text.startswith("[DIRECT:")
                pipeline_active = await _is_pipeline_active(bridge)

                if has_direct or not pipeline_active:
                    q = _get_rq_queue()

                    if current_job_id:
                        try:
                            old_job = Job.fetch(current_job_id, connection=q.connection)
                            old_job.cancel()
                        except Exception:
                            pass

                    job = q.enqueue(
                        "jobs.pipeline_job.run_pipeline_job",
                        session_id,
                        text,
                        user,
                        job_timeout="24h",
                    )
                    current_job_id = job.id

                    # Store job ID in Redis so reconnects can find it
                    r = await bridge._get_redis()
                    await r.set(f"session:{session_id}:job_id", job.id, ex=86400)
                else:
                    await bridge.route_client_message(msg)

            else:
                await bridge.route_client_message(msg)

    except WebSocketDisconnect:
        pass
    finally:
        relay_task.cancel()
        heartbeat_task.cancel()
        try:
            await asyncio.gather(relay_task, heartbeat_task, return_exceptions=True)
        except Exception:
            pass

        # Don't do full cleanup — keep state for reconnect
        # Worker keeps running, messages keep buffering
        await bridge.cleanup(full=False)
