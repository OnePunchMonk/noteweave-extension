# AsyncSessionStore

> God node · 38 connections · `backend/core/session_store.py`

## Connections by Relation

### contains
- [[session_store.py]] `EXTRACTED`

### method
- [[.disconnect_client()]] `EXTRACTED`
- [[.update_runtime()]] `EXTRACTED`
- [[.initialize_session()]] `EXTRACTED`
- [[.append_event()]] `EXTRACTED`
- [[.get_snapshot()]] `EXTRACTED`
- [[.set_pending()]] `EXTRACTED`
- [[.clear_pending()]] `EXTRACTED`
- [[.push_observation()]] `EXTRACTED`
- [[.push_answer()]] `EXTRACTED`
- [[.mark_client_connected()]] `EXTRACTED`
- [[.set_job_queued()]] `EXTRACTED`
- [[.clear_job()]] `EXTRACTED`
- [[.set_cancelled()]] `EXTRACTED`
- [[.set_workspace_meta()]] `EXTRACTED`
- [[.append_user_message()]] `EXTRACTED`
- [[.has_buffered_history()]] `EXTRACTED`
- [[.replay_history()]] `EXTRACTED`
- [[.is_pipeline_active()]] `EXTRACTED`
- [[.get_active_job_id()]] `EXTRACTED`
- [[.bind_instance()]] `EXTRACTED`

### uses
- [[RedisSession]] `INFERRED`
- [[WebSocketBridge]] `INFERRED`
- [[BaseSession]] `INFERRED`
- [[core/session.py — Redis-backed session state.  Three clean boundaries:   1. Redi]] `INFERRED`
- [[Default routing — subclasses may override.]] `INFERRED`
- [[Used by RQ worker processes. All Redis ops are sync (blocking is fine).]] `INFERRED`
- [[Persist pipeline state back to Redis.]] `INFERRED`
- [[Block up to RECONNECT_GRACE_SECONDS, polling every 2s. Returns True if reconnect]] `INFERRED`
- [[Dumb relay: Redis ↔ WebSocket.      NOT a BaseSession — agents never touch this.]] `INFERRED`
- [[Store session metadata in Redis so workers can read it.]] `INFERRED`
- [[Send a JSON message to the WebSocket. Returns False if WS is dead.]] `INFERRED`
- [[Replay buffered messages the client missed. Returns new index.]] `INFERRED`
- [[Forward live pubsub messages to WebSocket.          Args:             pubsub: pr]] `INFERRED`
- [[Ping every 25s. If WS is dead, exit silently.]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*