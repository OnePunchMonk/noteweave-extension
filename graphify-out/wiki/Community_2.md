# Community 2

> 110 nodes · cohesion 0.04

## Key Concepts

- **AsyncSessionStore** (38 connections) — `backend/core/session_store.py`
- **SyncSessionStore** (29 connections) — `backend/core/session_store.py`
- **RedisSession** (21 connections) — `backend/core/session.py`
- **WebSocketBridge** (18 connections) — `backend/core/session.py`
- **session.py** (15 connections) — `backend/core/session.py`
- **session_store.py** (15 connections) — `backend/core/session_store.py`
- **.disconnect_client()** (10 connections) — `backend/core/session_store.py`
- **._get_redis()** (9 connections) — `backend/core/session.py`
- **._publish()** (8 connections) — `backend/core/session.py`
- **buffer_key()** (8 connections) — `backend/core/session_store.py`
- **.update_runtime()** (7 connections) — `backend/core/session_store.py`
- **runtime_key()** (7 connections) — `backend/core/session_store.py`
- **job_key()** (6 connections) — `backend/core/session_store.py`
- **._wait_for_reconnect()** (5 connections) — `backend/core/session.py`
- **.append_event()** (5 connections) — `backend/core/session_store.py`
- **.get_snapshot()** (5 connections) — `backend/core/session_store.py`
- **.initialize_session()** (5 connections) — `backend/core/session_store.py`
- **state_key()** (5 connections) — `backend/core/session_store.py`
- **._is_client_connected()** (4 connections) — `backend/core/session.py`
- **active_key()** (4 connections) — `backend/core/session_store.py`
- **.clear_pending()** (4 connections) — `backend/core/session_store.py`
- **.push_answer()** (4 connections) — `backend/core/session_store.py`
- **.push_observation()** (4 connections) — `backend/core/session_store.py`
- **.set_pending()** (4 connections) — `backend/core/session_store.py`
- **cancelled_key()** (4 connections) — `backend/core/session_store.py`
- *... and 85 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/core/session.py`
- `backend/core/session_store.py`
- `backend/jobs/pipeline_job.py`

## Audit Trail

- EXTRACTED: 366 (85%)
- INFERRED: 63 (15%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*