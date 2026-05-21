"""
services/llm/usage.py — Per-session LLM usage logging.

Extracted from the old llm_provider.py during the LLM-client consolidation.
Every LLM call site (the unified LLM class, the few remaining direct SDK
sites) writes one JSONL line per call here so cost analysis and per-session
billing have a unified trail.

Usage:
    from services.llm import set_usage_context, record_llm_usage

    # Set once per pipeline run (e.g. pipeline_job entrypoint):
    set_usage_context(session_id="abc123", runs_dir=Path("runs"))

    # Then every record_llm_usage(...) call appends to
    # runs/abc123/llm_usage.jsonl. No-op outside the activated context
    # (CLI scripts, test runners, etc.).
"""
from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_usage_ctx: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "_usage_ctx", default=None,
)


def set_usage_context(session_id: str, runs_dir: Path) -> None:
    """Activate per-call token logging for the current async/thread context."""
    _usage_ctx.set({"session_id": session_id, "runs_dir": Path(runs_dir)})


def clear_usage_context() -> None:
    """Deactivate token logging."""
    _usage_ctx.set(None)


def get_active_user_id() -> Optional[str]:
    """Read the user_id bound by set_user_context for the current task.

    Returns None when no user is bound (e.g. health-check code paths).
    Meter wiring (quota.py) uses this to attribute Tavily/E3 increments
    to the right account without re-plumbing the call signature.
    """
    ctx = _usage_ctx.get()
    if not ctx:
        return None
    uid = (ctx.get("user_id") or "").strip()
    return uid or None


def set_user_context(user_id: str) -> None:
    """Bind the active user_id so LLM-internal token-usage logging can
    write to the `token_usage` Postgres table (the source of truth for
    the webapp dashboard). Without a user_id we still write the JSONL
    trail but the dashboard row is skipped.

    Pipeline job binds this once per turn alongside set_usage_context.
    """
    cur = _usage_ctx.get() or {}
    nxt = dict(cur)
    nxt["user_id"] = user_id or ""
    _usage_ctx.set(nxt)


def record_llm_usage(
    *,
    provider: str,
    model: str,
    label: str,
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    total_tokens: Optional[int],
    elapsed_s: float,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Write one record to runs/<session_id>/llm_usage.jsonl AND to the
    `token_usage` Postgres table (if user context is set).

    Module-level so any call site (LLM class, leftover direct-SDK code) can
    record usage without instantiating a provider. The Postgres write
    matters because the webapp dashboard reads only from `token_usage` —
    if a code path bypasses this function (or this function fails to
    insert), the user's per-agent / per-model tokens will under-report.
    Empirically: pre-fix, deep_analysis was the worst offender — its E3
    calls (often 7000+ tokens each) never made it to the dashboard.
    """
    ctx = _usage_ctx.get()
    if not ctx:
        return
    record: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": ctx["session_id"],
        "provider": provider,
        "model": model,
        "label": label or "unlabelled",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "elapsed_s": elapsed_s,
    }
    if extra:
        for k, v in extra.items():
            record.setdefault(k, v)
    try:
        log_path = ctx["runs_dir"] / ctx["session_id"] / "llm_usage.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:
        logger.warning("Failed to write llm_usage.jsonl: %s", e)

    # ── Postgres `token_usage` write — fire-and-forget, NEVER raises ──
    # Webapp dashboard reads from this table; missing rows here =
    # undercounting in the user-facing UI. Skip if user_id isn't on the
    # context (e.g. unit tests, scripts that don't go through pipeline_job).
    #
    # Double-counting guard: the agent loop calls record_llm_usage AND
    # log_token_usage explicitly, so when our caller comes from the
    # agent loop (extra carries no `from_stream_internal`), we skip the
    # Postgres write here. The dedicated LLM client `_record_*` methods
    # pass `from_stream_internal=True` so direct-LLM callers (deep_analysis,
    # chat_title, etc.) — which DON'T have a separate log_token_usage call
    # — still get their tokens to the dashboard.
    if not (extra and extra.get("from_stream_internal")):
        return
    user_id = (ctx.get("user_id") or "").strip()
    in_t = int(prompt_tokens or 0)
    out_t = int(completion_tokens or 0)
    if not user_id or (in_t == 0 and out_t == 0):
        return
    try:
        agent_label = "unknown"
        if extra and isinstance(extra, dict) and extra.get("agent"):
            agent_label = str(extra["agent"])
        else:
            # Fall back to deriving from the label string. Agent loop uses
            # `agent:<name>`; deep_analysis uses `enhanced_two_pass_p1` /
            # `enhanced_two_pass_p2`; etc.
            if label.startswith("agent:"):
                agent_label = label.split(":", 1)[1] or "unknown"
            elif label:
                # e.g. "enhanced_two_pass_p2" → "deep_analysis"
                if "two_pass" in label or "enhanced_two_pass" in label:
                    agent_label = "deep_analysis"
                elif label == "resume_summary":
                    agent_label = "compaction"
                elif label == "paperclip.router":
                    agent_label = "search.router"
                elif label.startswith("search."):
                    agent_label = label
                else:
                    agent_label = label[:40]

        # Direct psycopg2 INSERT to avoid asyncpg + event-loop coupling.
        # `record_llm_usage` is sync and may be called from threadpool
        # workers (e.g. E3 in run_in_executor) where there's no live
        # asyncio loop. Same pattern as core/llm_call_log.py.
        import os
        import psycopg2
        dsn = os.environ.get(
            "DATABASE_URL",
            "postgresql://noteweave:noteweave_pass_2024@localhost:5432/noteweave",
        )
        conn = None
        try:
            conn = psycopg2.connect(dsn)
            conn.autocommit = True
            cur = conn.cursor()
            # Record whether this call was served by the user's own
            # provider key (BYOK active for THIS provider, since
            # _resolve_key errors out instead of falling back when BYOK
            # is on). Used by finance reporting — BYOK calls cost us $0.
            byok_flag = False
            try:
                from core.byok_context import get_byok
                _b = get_byok()
                byok_flag = bool(_b is not None and _b.is_active())
            except Exception:
                pass
            cur.execute(
                """
                INSERT INTO token_usage (user_id, session_id, agent, model, input_tokens, output_tokens, byok)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (user_id, ctx["session_id"], agent_label, model or "unknown", in_t, out_t, byok_flag),
            )
        finally:
            if conn is not None:
                try: conn.close()
                except Exception: pass
        # Bump the running total on users.tokens_used so the dashboard
        # header + the gating logic in core/quota.py see the right number.
        # Skip the bump when the call was BYOK — those tokens didn't come
        # out of the user's platform allowance; counting them would let
        # BYOK usage trigger a false "you're out of tokens" upsell.
        # (We still wrote the token_usage row above with byok=True so
        # finance reporting can see the volume.)
        if not byok_flag:
            try:
                conn2 = psycopg2.connect(dsn)
                conn2.autocommit = True
                cur2 = conn2.cursor()
                cur2.execute(
                    "UPDATE users SET tokens_used = COALESCE(tokens_used, 0) + %s WHERE id = %s",
                    (in_t + out_t, user_id),
                )
                conn2.close()
            except Exception:
                pass
    except Exception as e:
        logger.warning("token_usage insert failed (label=%s): %s", label, e)
