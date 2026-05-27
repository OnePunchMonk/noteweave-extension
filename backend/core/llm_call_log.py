"""
core/llm_call_log.py — Local Postgres index of every OpenAI LLM call.

Each row points to the corresponding Portkey trace via portkey_url. Use this
table to query "all calls by user X in session Y" inside our own DB, then
click portkey_url to inspect the full prompt/completion in Portkey's UI.

Schema lives in noteweave_observability.llm_calls (created out-of-band).

Write path is fire-and-forget: callers shouldn't block on the INSERT, and
failures must never break the LLM call. We use a background thread + sync
psycopg2 because the LLM stream is itself blocking and we have no event
loop in the worker context for asyncpg.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from queue import Empty, Queue
from typing import Any

logger = logging.getLogger(__name__)


def _portkey_url_for(trace_id: str | None) -> str | None:
    """Build a deep link into Portkey's logs view, filtered by trace_id.

    Real Portkey UI URL shape (from app.portkey.ai):
        https://app.portkey.ai/organisation/{ORG_ID}/logs?traceId={TRACE_ID}

    The org_id is per-account and must be supplied via PORTKEY_ORG_ID env var
    — Portkey's API doesn't return it on inference responses. Without it we
    fall back to a generic search URL that still contains the trace_id in
    plain text so you can copy-paste into the dashboard.

    Override the whole template via PORTKEY_DASHBOARD_URL_TEMPLATE if
    Portkey changes their routing. Template gets one substitution:
    {trace_id} (and {org_id} when set).
    """
    if not trace_id:
        return None
    org_id = (os.environ.get("PORTKEY_ORG_ID") or "").strip()
    explicit = os.environ.get("PORTKEY_DASHBOARD_URL_TEMPLATE")
    if explicit:
        return explicit.format(trace_id=trace_id, org_id=org_id)
    if org_id:
        return f"https://app.portkey.ai/organisation/{org_id}/logs?traceId={trace_id}"
    # No org_id known yet — still useful: the URL contains the trace_id, so
    # the user can paste it into the Portkey dashboard's search bar.
    return f"https://app.portkey.ai/logs?traceId={trace_id}"


# ── Async write queue ────────────────────────────────────────────────────────

_queue: "Queue[dict[str, Any] | None]" = Queue(maxsize=10_000)
_worker_started = False
_worker_lock = threading.Lock()


def _writer_loop() -> None:
    """Background daemon: drain queue → batch INSERT into Postgres."""
    import psycopg2
    from psycopg2.extras import execute_values

    while True:
        try:
            first = _queue.get()
        except Exception:
            continue
        if first is None:
            return  # shutdown sentinel

        batch = [first]
        # Opportunistic batching — drain up to 100 more if they're already
        # waiting. Reduces FDB roundtrip count under load.
        for _ in range(100):
            try:
                nxt = _queue.get_nowait()
            except Empty:
                break
            if nxt is None:
                _queue.put(None)  # propagate shutdown to next loop iter
                break
            batch.append(nxt)

        try:
            dsn = os.environ.get(
                "DATABASE_URL",
                "postgresql://noteweave:noteweave_pass_2024@localhost:5432/noteweave",
            )
            conn = psycopg2.connect(dsn)
            conn.autocommit = True
            cur = conn.cursor()
            inserts = [r for r in batch if r.get("_op", "insert") == "insert"]
            enrichments = [r for r in batch if r.get("_op") == "enrich_tokens"]
            if inserts:
                rows = [
                    (
                        r.get("trace_id"),
                        r.get("openai_request_id"),
                        r.get("user_id"),
                        r.get("session_id"),
                        r.get("agent_name"),
                        r.get("iteration"),
                        r.get("model"),
                        r.get("status"),
                        r.get("finish_reason"),
                        r.get("duration_ms"),
                        r.get("prompt_tokens"),
                        r.get("completion_tokens"),
                        r.get("total_tokens"),
                        r.get("error_message"),
                        r.get("portkey_url"),
                    )
                    for r in inserts
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO noteweave_observability.llm_calls
                      (trace_id, openai_request_id, user_id, session_id, agent_name,
                       iteration, model, status, finish_reason, duration_ms,
                       prompt_tokens, completion_tokens, total_tokens, error_message,
                       portkey_url)
                    VALUES %s
                    """,
                    rows,
                )
            # Enrichments are serialized one-by-one — each one targets
            # exactly one llm_calls row identified by the most-recent
            # token-less row for that trace_id. Cheap (indexed by
            # trace_id) and idempotent: a second enrich for the same
            # call no-ops because prompt_tokens is no longer NULL.
            for r in enrichments:
                cur.execute(
                    """
                    UPDATE noteweave_observability.llm_calls
                       SET prompt_tokens = COALESCE(prompt_tokens, %s),
                           completion_tokens = COALESCE(completion_tokens, %s),
                           total_tokens = COALESCE(total_tokens, %s),
                           model = COALESCE(model, %s)
                     WHERE id = (
                       SELECT id FROM noteweave_observability.llm_calls
                        WHERE trace_id = %s AND prompt_tokens IS NULL
                        ORDER BY id DESC
                        LIMIT 1
                     )
                    """,
                    (
                        r.get("prompt_tokens"),
                        r.get("completion_tokens"),
                        r.get("total_tokens"),
                        r.get("model"),
                        r.get("trace_id"),
                    ),
                )
            conn.close()
        except Exception:
            logger.exception("llm_call_log: failed to write batch of %d", len(batch))


def _ensure_worker() -> None:
    global _worker_started
    if _worker_started:
        return
    with _worker_lock:
        if _worker_started:
            return
        t = threading.Thread(target=_writer_loop, name="llm-call-logger", daemon=True)
        t.start()
        _worker_started = True


def log_llm_call(
    *,
    trace_id: str | None,
    openai_request_id: str | None,
    user_id: str | None,
    session_id: str | None,
    agent_name: str | None,
    iteration: int | None,
    model: str | None,
    status: int | None,
    finish_reason: str | None = None,
    duration_ms: int | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    error_message: str | None = None,
) -> None:
    """Enqueue one LLM-call record. Returns immediately; the actual INSERT
    happens on a background thread. Safe to call from any code path.
    """
    try:
        _ensure_worker()
        _queue.put_nowait(
            {
                "_op": "insert",
                "trace_id": trace_id,
                "openai_request_id": openai_request_id,
                "user_id": user_id,
                "session_id": session_id,
                "agent_name": agent_name,
                "iteration": iteration,
                "model": model,
                "status": status,
                "finish_reason": finish_reason,
                "duration_ms": duration_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "error_message": error_message,
                "portkey_url": _portkey_url_for(trace_id),
            }
        )
    except Exception:
        # Last-resort: never let logging break the call.
        logger.exception("llm_call_log.enqueue failed (trace_id=%s)", trace_id)


def enrich_llm_call_tokens(
    *,
    trace_id: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    model: str | None = None,
) -> None:
    """Fill in token counts on the most-recent llm_calls row for this
    trace_id that has NULL tokens.

    Pair-call to log_llm_call: the httpx hook inserts the row at response
    time (headers only — no usage data in headers for streaming calls);
    this fills the tokens in once the stream finishes and the parsed
    usage object is in hand. WHERE prompt_tokens IS NULL means a second
    LLM call on the same trace_id won't accidentally overwrite tokens
    from an earlier call. Serialized via the same write queue so it can't
    race the original INSERT.

    This is the ONLY token write to llm_calls. The billing path
    (`token_usage` table, written by record_llm_usage) is independent —
    enrichment here cannot double-count anything against quota.
    """
    if not trace_id:
        return
    if prompt_tokens is None and completion_tokens is None and total_tokens is None:
        return
    try:
        _ensure_worker()
        _queue.put_nowait(
            {
                "_op": "enrich_tokens",
                "trace_id": trace_id,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "model": model,
            }
        )
    except Exception:
        logger.exception("llm_call_log.enrich_tokens enqueue failed (trace_id=%s)", trace_id)
