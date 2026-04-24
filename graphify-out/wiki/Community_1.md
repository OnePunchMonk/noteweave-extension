# Community 1

> 170 nodes

## Key Concepts

- **AsyncSessionStore** (60 connections) — `backend/core/session_store.py`
- **SyncSessionStore** (38 connections) — `backend/core/session_store.py`
- **RedisSession** (25 connections) — `backend/core/session.py`
- **session.py** (19 connections) — `backend/core/session.py`
- **users.py** (18 connections) — `backend/routes/users.py`
- **WebSocketBridge** (18 connections) — `backend/core/session.py`
- **session_store.py** (18 connections) — `backend/core/session_store.py`
- **.update_runtime()** (12 connections) — `backend/core/session_store.py`
- **.disconnect_client()** (12 connections) — `backend/core/session_store.py`
- **runtime_key()** (10 connections) — `backend/core/session_store.py`
- **._publish()** (9 connections) — `backend/core/session.py`
- **._get_redis()** (9 connections) — `backend/core/session.py`
- **buffer_key()** (9 connections) — `backend/core/session_store.py`
- **._wait_for_reconnect()** (6 connections) — `backend/core/session.py`
- **job_key()** (6 connections) — `backend/core/session_store.py`
- **._is_client_connected()** (5 connections) — `backend/core/session.py`
- **state_key()** (5 connections) — `backend/core/session_store.py`
- **remembered_approvals_key()** (5 connections) — `backend/core/session_store.py`
- **.initialize_session()** (5 connections) — `backend/core/session_store.py`
- **.clear_pending()** (5 connections) — `backend/core/session_store.py`
- **.append_event()** (5 connections) — `backend/core/session_store.py`
- **.get_snapshot()** (5 connections) — `backend/core/session_store.py`
- **pipeline_state_key()** (4 connections) — `backend/core/session_store.py`
- **active_key()** (4 connections) — `backend/core/session_store.py`
- **client_connected_key()** (4 connections) — `backend/core/session_store.py`
- *... and 145 more nodes in this community*

## Relationships

- [[Community 3]] (5 shared connections)
- [[Community 7]] (4 shared connections)
- [[Community 14]] (1 shared connections)

## Source Files

- `backend/core/session.py`
- `backend/core/session_store.py`
- `backend/jobs/pipeline_job.py`
- `backend/routes/users.py`

## Audit Trail

- EXTRACTED: 529 (84%)
- INFERRED: 99 (16%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*