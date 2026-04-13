# Community 6

> 65 nodes

## Key Concepts

- **WebSocketBridge** (22 connections) — `backend/core/session.py`
- **RedisSession** (17 connections) — `backend/core/session.py`
- **session.py** (15 connections) — `backend/core/session.py`
- **._publish()** (8 connections) — `backend/core/session.py`
- **BaseSession** (7 connections) — `backend/core/session.py`
- **.send()** (7 connections) — `backend/core/session.py`
- **._get_redis()** (6 connections) — `backend/core/session.py`
- **websocket.py** (4 connections) — `backend/routes/websocket.py`
- **_is_pipeline_active()** (3 connections) — `backend/routes/websocket.py`
- **websocket_endpoint()** (3 connections) — `backend/routes/websocket.py`
- **routes/websocket.py — WebSocket endpoint backed by Redis + RQ.  Supports reconne** (3 connections) — `backend/routes/websocket.py`
- **Check if a worker is currently running a pipeline for this session.** (3 connections) — `backend/routes/websocket.py`
- **_default_state()** (3 connections) — `backend/core/session.py`
- **.save_state()** (3 connections) — `backend/core/session.py`
- **.send_done()** (3 connections) — `backend/core/session.py`
- **.init_redis_state()** (3 connections) — `backend/core/session.py`
- **.replay_missed()** (3 connections) — `backend/core/session.py`
- **.relay_from_redis()** (3 connections) — `backend/core/session.py`
- **.route_client_message()** (3 connections) — `backend/core/session.py`
- **.cleanup()** (3 connections) — `backend/core/session.py`
- **pipeline_job.py** (2 connections) — `backend/jobs/pipeline_job.py`
- **run_pipeline_job()** (2 connections) — `backend/jobs/pipeline_job.py`
- **jobs/pipeline_job.py — RQ job entry point for running agent pipelines.  RQ worke** (2 connections) — `backend/jobs/pipeline_job.py`
- **Sync entry point called by RQ worker.** (2 connections) — `backend/jobs/pipeline_job.py`
- **_get_rq_queue()** (2 connections) — `backend/routes/websocket.py`
- *... and 40 more nodes in this community*

## Relationships

- [[Community 2]] (2 shared connections)
- [[Community 10]] (2 shared connections)
- [[Community 0]] (1 shared connections)
- [[Community 1]] (1 shared connections)

## Source Files

- `backend/core/session.py`
- `backend/jobs/pipeline_job.py`
- `backend/routes/websocket.py`

## Audit Trail

- EXTRACTED: 176 (94%)
- INFERRED: 12 (6%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*