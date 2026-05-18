"""
core/portkey_context.py — ContextVar-based trace context for Portkey.

Stores the current chat's trace_id (= noteweave session_id) and a few
metadata fields the Portkey dashboard uses for filtering. ContextVars
propagate across asyncio tasks automatically, so a value set at the
WebSocket handler or pipeline_job entry is visible to every LLM call
inside the agent loop without thread-local plumbing.

Bind at task boundaries:
    set_trace(session_id, user_id, chat_session=session_id)

Update inside agents:
    push_agent(name="orchestrator", iteration=0)
    ... LLM call here picks up agent=orchestrator, iteration=0 ...
    push_agent(name="exploration", iteration=2)

Read on each LLM call:
    headers = portkey_extra_headers()
    # → {"x-portkey-trace-id": "<session_id>",
    #    "x-portkey-metadata": "{\"_user\":\"<user_id>\", ...}"}
"""

from __future__ import annotations

import contextvars
from typing import Any

# Top-level: one chat session = one Portkey trace.
_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "portkey.trace_id", default=None
)
_user_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "portkey.user_id", default=None
)
# Free-form additional metadata (agent name, iteration, etc.). Stays out of
# the top-level trace_id so we can mutate it mid-flow.
_extra_metadata: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "portkey.extra_metadata", default={}
)
# When True, every LLM call from this task tree gets
# `x-portkey-debug: false` — Portkey routes the call (we keep gateway
# features like fallback + cost metrics) but does NOT persist prompt or
# completion bodies. Used for users who toggle "no data for training"
# on the dashboard.
_opt_out_training: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "portkey.opt_out_training", default=False
)


def set_opt_out_training(opt_out: bool) -> None:
    """Bind the opt-out flag for the current task tree.

    Called once per request alongside set_trace() — typically from the
    pipeline_job entry point after we load the user row.
    """
    _opt_out_training.set(bool(opt_out))


def get_opt_out_training() -> bool:
    return _opt_out_training.get()


def set_trace(
    trace_id: str | None,
    user_id: str | None = None,
    **extra: Any,
) -> None:
    """Bind a Portkey trace_id + user_id for the current task tree.

    Idempotent — call at WS accept, at pipeline_job entry, anywhere we cross
    a process boundary or receive a new request. Extra kwargs become
    metadata that shows up alongside _user in the dashboard.
    """
    _trace_id.set(trace_id or None)
    _user_id.set(user_id or None)
    if extra:
        merged = {**_extra_metadata.get(), **{k: str(v) for k, v in extra.items() if v is not None}}
        _extra_metadata.set(merged)


def push_metadata(**fields: Any) -> None:
    """Merge fields into the current task's metadata. Use to track agent
    name, iteration, tool name, etc. as the ReACT loop progresses.
    """
    cleaned = {k: str(v) for k, v in fields.items() if v is not None}
    if not cleaned:
        return
    _extra_metadata.set({**_extra_metadata.get(), **cleaned})


def clear() -> None:
    """Reset all trace state. Useful between WS messages on the same
    connection if you want clean trace boundaries per turn."""
    _trace_id.set(None)
    _user_id.set(None)
    _extra_metadata.set({})


def get_trace_id() -> str | None:
    return _trace_id.get()


def get_user_id() -> str | None:
    return _user_id.get()


def build_metadata_header() -> dict[str, Any]:
    """Compose the value that goes into the `x-portkey-metadata` header.

    `_user` is Portkey's reserved field for user-level analytics. Everything
    else is arbitrary, surfaced as filterable columns in the dashboard.

    Returns {} when nothing is bound, so callers can `.update(...)` safely.
    """
    out: dict[str, Any] = {}
    uid = _user_id.get()
    if uid:
        out["_user"] = uid
    extras = _extra_metadata.get()
    if extras:
        # Portkey requires string values ≤ 128 chars per their docs.
        for k, v in extras.items():
            s = str(v)
            if len(s) > 128:
                s = s[:125] + "..."
            out[k] = s
    # Tag BYOK sessions so the dashboard can filter platform vs user-paid
    # traffic. We still want logs on BYOK calls for product analytics —
    # just labelled so spend isn't conflated with platform usage.
    try:
        from core.byok_context import get_byok
        byok = get_byok()
        if byok is not None and byok.is_active():
            out["byok"] = "1"
    except Exception:
        pass
    return out
