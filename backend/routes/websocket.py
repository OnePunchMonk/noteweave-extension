"""
routes/websocket.py — Dumb WebSocket relay backed by Redis + RQ.

This handler is a transport pipe. It does three things:
  1. Relay: subscribes to Redis pubsub, forwards to WS.
  2. Route: receives from WS, pushes to Redis queues.
  3. Replay: on connect/reconnect, replays buffered messages the client missed.

It NEVER propagates WS errors upward. If the socket dies, the relay exits
silently. Messages are safe in Redis. The pipeline never sees a WS failure.

Idle timeout: 2 hours of no client messages → close with code 4002.

Protocol:
  Client → Server:
    {type: "message", text: "..."}         new pipeline request
    {type: "user_answer", text: "..."}     answer to ask_user
    {type: "observation", result: "..."}   client-side tool result
    {type: "approval", decision: "..."}    approve/cycle
    {type: "workspace_path", path, workspace_summary}
    {type: "stop"}                         cancel pipeline
    {type: "pong"}                         heartbeat response

  Server → Client:
    {type: "session_snapshot", ...}        session state on connect
    {type: "restore_start"}                before replaying history
    {type: "restore_end"}                  after replaying history
    {type: "reconnected", replayed: N}     replay complete
    {type: "ping"}                         heartbeat every 25s
    {type: "idle_timeout"}                 before closing idle session
    ... plus all pipeline events relayed from Redis
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query

from redis import Redis
from rq import Queue
from rq.job import Job
from rq.command import send_stop_job_command

from core.auth import verify_token, AuthError, user_kill_channel
from core.config import get_settings
from core.session import WebSocketBridge
from core.session_store import state_key

router = APIRouter()
logger = logging.getLogger(__name__)

IDLE_TIMEOUT_SECONDS = 7200  # 2 hours


def _get_rq_queue() -> Queue:
    import os
    conn = Redis.from_url(get_settings().redis_url)
    queue_name = os.environ.get("NW_QUEUE") or "noteweave"
    return Queue(queue_name, connection=conn)


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(""),
    last_index: int = Query(0),
    instance_id: str = Query(""),
    host_app: str = Query(""),
) -> None:
    # ── Auth ──
    try:
        user = await verify_token(token)
    except AuthError as e:
        logger.warning("[ws] Auth failed for %s: %s", session_id, e)
        await websocket.close(code=4001, reason="Unauthorized")
        return

    # ── Resolve session ID (instance mapping) ──
    resolved_id = session_id
    if instance_id:
        logger.debug("[ws] Resolving instance mapping: session=%s instance=%s", session_id, instance_id)
        probe = WebSocketBridge(ws=websocket, session_id=session_id, user=user)
        await probe._get_redis()
        assert probe.store is not None
        if session_id == "current":
            mapped = await probe.store.resolve_instance_session(
                user.get("user_id", ""), instance_id)
            # Unguessable per-session id. Previously fell back to a
            # millisecond timestamp, which let any authed user brute-force
            # other users' session ids and hijack their stream.
            resolved_id = mapped or f"ext_{uuid.uuid4().hex}"
            logger.info("[ws] Instance %s resolved to session %s", instance_id, resolved_id)

    # ── Ownership check ──
    # A session is bound to the first user who connected to it. Any other
    # caller — even with a valid token — must be rejected, otherwise they
    # can read another user's chat history, runtime state, and live events
    # by guessing/learning a session_id.
    try:
        from core.redis_client import get_redis as _get_redis_client
        _r = await _get_redis_client()
        existing_owner = await _r.hget(state_key(resolved_id), "user_id")
        if isinstance(existing_owner, bytes):
            existing_owner = existing_owner.decode()
        caller_id = user.get("user_id", "")
        if existing_owner and caller_id and existing_owner != caller_id:
            logger.warning(
                "[ws:%s] Ownership mismatch: session owner=%s caller=%s — rejecting",
                resolved_id, existing_owner, caller_id)
            await websocket.close(code=4003, reason="Forbidden")
            return
    except Exception as e:
        logger.warning("[ws:%s] Ownership check failed (%s) — closing", resolved_id, e)
        try:
            await websocket.close(code=1011, reason="Internal error")
        except Exception:
            pass
        return

    # ── Accept ──
    logger.info("[ws:%s] Accepting (instance=%s)", resolved_id, instance_id)
    await websocket.accept()

    bridge = WebSocketBridge(ws=websocket, session_id=resolved_id, user=user)
    await bridge.init_redis_state(host_app=host_app or None)

    if instance_id:
        await bridge._get_redis()
        assert bridge.store is not None
        await bridge.store.bind_instance(user.get("user_id", ""), instance_id)

    # ── Subscribe to pubsub BEFORE replay to avoid missing live messages ──
    # But don't start forwarding yet — replay first, then relay.
    r = await bridge._get_redis()
    pubsub = r.pubsub()
    await pubsub.subscribe(f"channel:session:{bridge.session_id}")

    # ── Replay buffered messages on connect/reconnect ──
    has_history = await bridge.has_buffered_history()
    replay_from = last_index if last_index > 0 else (0 if has_history else None)
    replayed_up_to = last_index  # track where replay ends
    logger.info("[ws:%s] Replay: has_history=%s, last_index=%d, replay_from=%s",
                resolved_id, has_history, last_index, replay_from)
    if replay_from is not None:
        if replay_from == 0:
            await bridge.send_json({"type": "restore_start"})
        replayed_up_to = await bridge.replay_missed(replay_from)
        if replay_from == 0:
            await bridge.send_json({"type": "restore_end"})
        await bridge.send_json({"type": "reconnected", "replayed": replayed_up_to - replay_from})

    # ── Send session snapshot (includes pending_input for tool re-execution) ──
    snapshot = await bridge.get_snapshot()
    await bridge.send_json(snapshot)

    # ── Start relay from pubsub (already subscribed — won't miss messages) ──
    # Pass the pre-subscribed pubsub and the replay cutoff to deduplicate.
    relay_task = asyncio.create_task(
        bridge.relay_from_pubsub(pubsub, skip_until_buffer_index=replayed_up_to))
    heartbeat_task = asyncio.create_task(bridge.heartbeat(interval=25))

    # ── Account-deletion kill listener ──
    # Subscribed alongside the session pubsub so a deleted user's live
    # extension is force-disconnected (auth is checked once at connect; without
    # this the socket keeps streaming until the user closes VS Code).
    kill_pubsub = r.pubsub()
    await kill_pubsub.subscribe(user_kill_channel(user.get("user_id", "")))

    async def _kill_listener():
        try:
            async for raw in kill_pubsub.listen():
                if raw is None or raw.get("type") != "message":
                    continue
                logger.info("[ws:%s] Kill signal received — closing socket", resolved_id)
                try:
                    await websocket.close(code=4001, reason="Account deleted")
                except Exception:
                    pass
                return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[ws:%s] Kill listener error: %s", resolved_id, e)

    kill_task = asyncio.create_task(_kill_listener())

    # ── Periodic re-verify ──
    # Cheap insurance against stale auth: every 5 minutes, re-run verify_token
    # against the same token used at connect. Catches deletions that somehow
    # missed the kill-pubsub (e.g. publisher crashed, redis restart, cross-host
    # race), expired ext_tokens on long-lived sockets, and revoked-floor hits.
    REVERIFY_INTERVAL_SECONDS = 300

    async def _reverify_watchdog():
        while True:
            try:
                await asyncio.sleep(REVERIFY_INTERVAL_SECONDS)
                try:
                    await verify_token(token)
                except AuthError as e:
                    logger.info("[ws:%s] Re-verify failed (%s) — closing", resolved_id, e)
                    try:
                        await websocket.close(code=4001, reason="Token revoked")
                    except Exception:
                        pass
                    return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("[ws:%s] Re-verify watchdog error: %s", resolved_id, e)

    reverify_task = asyncio.create_task(_reverify_watchdog())

    # ── Recover job ID if pipeline is already running (reconnect) ──
    current_job_id: str | None = None
    if await bridge.is_pipeline_active():
        await bridge._get_redis()
        assert bridge.store is not None
        current_job_id = await bridge.store.get_active_job_id()
        logger.info("[ws:%s] Reconnected to active pipeline, job=%s", resolved_id, current_job_id)

    # ── Idle watchdog (separate task — doesn't interfere with receive_text) ──
    _last_activity = time.monotonic()
    _idle_close = asyncio.Event()

    async def _idle_watchdog():
        while not _idle_close.is_set():
            await asyncio.sleep(60)
            if time.monotonic() - _last_activity > IDLE_TIMEOUT_SECONDS:
                logger.info("[ws:%s] Idle timeout (%ds)", resolved_id, IDLE_TIMEOUT_SECONDS)
                await bridge.send_json({"type": "idle_timeout"})
                _idle_close.set()
                # Close the WS to unblock receive_text
                try:
                    await websocket.close(code=4002, reason="Idle timeout")
                except Exception:
                    pass

    idle_task = asyncio.create_task(_idle_watchdog())

    # ── Main receive loop ──
    try:
        while True:
            raw = await websocket.receive_text()
            _last_activity = time.monotonic()
            msg = json.loads(raw)
            t = msg.get("type")

            if t in ("pong", "ping"):
                continue

            logger.debug("[ws:%s] Received: type=%s", resolved_id, t)

            if t == "stop":
                logger.info("[ws:%s] Stop requested (job=%s)", resolved_id, current_job_id)
                # Set cancellation flag FIRST — worker checks this every iteration
                assert bridge.store is not None
                await bridge.store.set_cancelled()
                if current_job_id:
                    try:
                        q = _get_rq_queue()
                        Job.fetch(current_job_id, connection=q.connection).cancel()
                    except Exception:
                        pass
                    current_job_id = None
                # Drain any pending answer/observation queues. If the agent
                # was paused on an ask_user when the user stopped, the next
                # pipeline that runs would otherwise eat that stale answer
                # as its first input. Same risk for client-side tool
                # observations enqueued by the killed worker.
                try:
                    from core.session_store import answer_queue_key, obs_queue_key
                    redis_conn = await bridge._get_redis()
                    await redis_conn.delete(answer_queue_key(resolved_id))
                    await redis_conn.delete(obs_queue_key(resolved_id))
                except Exception as e:
                    logger.warning("[ws:%s] Failed to drain queues on stop: %s",
                                   resolved_id, e)
                # Clear the pending-input snapshot so the UI doesn't try
                # to re-surface a permission/ask_user prompt on reconnect.
                try:
                    await bridge.store.clear_pending()
                except Exception:
                    pass
                # Buffer + publish stop messages so client sees them immediately
                await bridge.store.append_event(
                    {"type": "stream", "agent": "system", "text": "Pipeline stopped by user."},
                    publish_live=True)
                await bridge.store.append_event(
                    {"type": "done", "message": "Stopped."},
                    publish_live=True)

            elif t == "compact":
                # User clicked the context-meter ring. Enqueue a one-shot
                # compaction job — runs in the same RQ worker pool as
                # normal pipeline jobs, but doesn't run the agent loop.
                logger.info("[ws:%s] Manual compaction requested", resolved_id)
                assert bridge.store is not None
                # Refresh active flag so the worker can find the session.
                r = await bridge._get_redis()
                await r.set(f"session:{resolved_id}:active", "1", ex=86400)
                q = _get_rq_queue()
                try:
                    job = q.enqueue(
                        "jobs.compact_job.run_compact_job",
                        resolved_id, user,
                        job_timeout=120,  # compaction is bounded — 2 min cap
                    )
                    logger.info("[ws:%s] Enqueued compaction job %s",
                                resolved_id, job.id)
                except Exception as e:
                    logger.warning("[ws:%s] Failed to enqueue compaction: %s",
                                   resolved_id, e)
                    await bridge.store.append_event(
                        {"type": "stream", "agent": "system",
                         "text": "(compaction request failed — try again later)"},
                        publish_live=True)

            elif t == "message":
                text = msg.get("text", "")
                logger.info("[ws:%s] New message: %.80s", resolved_id, text)

                # If the client explicitly flagged this as an interjection,
                # route to the answer queue so the running agent's
                # interjection listener can pick it up.
                # Non-interjection messages (e.g. explore mode starting a fresh
                # query while a pipeline is technically still marked active) fall
                # through to the normal pipeline-start path, which cancels any
                # running job first.
                assert bridge.store is not None
                is_interject = bool(msg.get("interject"))
                if is_interject:
                    logger.info("[ws:%s] Routing mid-run message as interjection", resolved_id)
                    await bridge.record_user_message(text, source="interjection")
                    await bridge.store.push_answer(text)
                    continue

                # Per-agent model overrides from the extension's settings panel.
                # Optional — agents fall back to the module defaults when missing.
                # Persisted to pipeline_state so RQ workers pick them up on init.
                model_overrides = msg.get("model_overrides")
                if isinstance(model_overrides, dict):
                    try:
                        await bridge.store.set_model_overrides(model_overrides)
                    except Exception as e:
                        logger.warning("[ws:%s] set_model_overrides failed: %s",
                                       resolved_id, e)

                # Check quota before running pipeline — but ONLY when the
                # user is on platform keys. If they have BYOK active, the LLM
                # calls hit their own provider account, so our platform-side
                # token quota doesn't apply.
                uid = user.get("user_id", "")
                byok_active = False
                if uid:
                    try:
                        from core.byok_store import load_for_user as _load_byok
                        byok_active = (await _load_byok(uid)).is_active()
                    except Exception as bx:
                        logger.warning("[ws:%s] byok lookup failed (treating as platform): %s",
                                       resolved_id, bx)
                if not byok_active:
                    # Full quota gate via core.quota — handles three
                    # cases the old check_quota missed:
                    #   1. Trial expired (sub_status='trial_expired' OR
                    #      sub_status='trialing' AND trial_ends_at < now)
                    #   2. PAYG users with payg_enabled (always pass)
                    #   3. admin_override accounts (always pass)
                    #
                    # The reason field surfaces to the FE so it can render
                    # a specific message ("trial ended" vs "tokens out")
                    # instead of one generic upsell string.
                    from core.quota import assert_can_call_llm, QuotaExceeded
                    try:
                        await assert_can_call_llm(uid)
                    except QuotaExceeded as qe:
                        message_map = {
                            "trial_expired": "Your 14-day free trial has ended. Upgrade to Pro or Premium to continue.",
                            "tokens":        "You've used all your tokens this month. Upgrade or enable pay-as-you-go.",
                            "analyses":      "You've used all your deep-analysis credits. Upgrade your plan to keep going.",
                            "web_searches":  "You've used all your web searches this month. Upgrade or enable pay-as-you-go.",
                            "unknown_user":  "Account not found — try signing in again.",
                        }
                        msg = message_map.get(qe.reason, "Quota exceeded. Upgrade your plan to continue.")
                        logger.warning("[ws:%s] gate refused: reason=%s plan=%s",
                                       resolved_id, qe.reason, qe.plan)
                        await bridge.store.append_event(
                            {"type": "quota_exceeded",
                             "reason": qe.reason,
                             "plan": qe.plan,
                             "message": msg},
                            publish_live=True)
                        continue

                await bridge.record_user_message(text, source="message")

                q = _get_rq_queue()

                # Cancel any in-flight job for THIS session. The previous
                # version only checked the local `current_job_id`, which is
                # per-WS-connection — if the client disconnected and
                # reconnected between messages (Jayanth, 2026-05-12), the
                # new WS handler had no idea a prior job was still running,
                # so two pipelines raced on the same session state. Now we
                # consult the persisted job_id in Redis, which survives
                # WS reconnects.
                assert bridge.store is not None
                prior_job_id = await bridge.store.get_active_job_id() or current_job_id
                if prior_job_id:
                    # Signal the running agent loop to exit at its next
                    # iteration check. `cancel()` alone only stops queued
                    # jobs — for already-running ones we need both the
                    # session-level cancel flag (the agent loop polls
                    # is_cancelled() every iteration) and rq's stop command
                    # (graceful kill, falls back to SIGKILL on the worker).
                    try:
                        await bridge.store.set_cancelled()
                    except Exception:
                        pass
                    try:
                        Job.fetch(prior_job_id, connection=q.connection).cancel()
                    except Exception:
                        pass
                    try:
                        send_stop_job_command(q.connection, prior_job_id)
                    except Exception:
                        # Job already finished or worker missing — fine.
                        pass

                    # Wait briefly for the OLD job to actually exit before
                    # we clear the cancel flag and enqueue the new one.
                    # Without this poll, the cancel flag gets cleared
                    # before the OLD loop has a chance to read it.
                    import asyncio as _asyncio
                    for _ in range(20):  # up to ~2s
                        try:
                            old = Job.fetch(prior_job_id, connection=q.connection)
                            if old.get_status(refresh=True) in ("finished", "failed", "canceled", "stopped"):
                                break
                        except Exception:
                            break
                        await _asyncio.sleep(0.1)

                # Clear cancellation flag now that the OLD job has had a
                # chance to exit — the NEW job needs a clean slate.
                await bridge.store.clear_cancelled()

                # Set active BEFORE enqueue to avoid race
                r = await bridge._get_redis()
                await r.set(f"session:{resolved_id}:active", "1", ex=86400)

                job = q.enqueue(
                    "jobs.pipeline_job.run_pipeline_job",
                    resolved_id, text, user,
                    job_timeout="24h",
                )
                current_job_id = job.id
                logger.info("[ws:%s] Enqueued job %s", resolved_id, job.id)
                assert bridge.store is not None
                await bridge.store.set_job_queued(job.id)

            elif t == "user_answer":
                logger.info("[ws:%s] User answer: %.80s", resolved_id, msg.get("text", ""))
                await bridge.record_user_message(msg.get("text", ""), source="user_answer")
                await bridge.route_client_message(msg)

            else:
                await bridge.route_client_message(msg)

    except WebSocketDisconnect:
        logger.info("[ws:%s] Client disconnected", resolved_id)
    except Exception as e:
        logger.exception("[ws:%s] Unexpected error: %s", resolved_id, e)
    finally:
        # Cancel all background tasks silently
        for task in (relay_task, heartbeat_task, idle_task, kill_task, reverify_task):
            task.cancel()
        await asyncio.gather(
            relay_task, heartbeat_task, idle_task, kill_task, reverify_task,
            return_exceptions=True)
        try:
            await kill_pubsub.unsubscribe()
            await kill_pubsub.close()
        except Exception:
            pass

        # Mark client disconnected but keep all state for reconnect
        try:
            await bridge.cleanup(full=False)
        except Exception as cleanup_exc:
            logger.warning("[ws:%s] Cleanup failed: %s", resolved_id, cleanup_exc)
        logger.info("[ws:%s] Handler exited — session state preserved in Redis", resolved_id)
