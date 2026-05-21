"""
core/database.py — Async PostgreSQL client (asyncpg) for user management,
ext tokens, and usage tracking.

Replaces Supabase with direct local PostgreSQL.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import uuid
from datetime import datetime

import asyncpg

from core.config import get_settings

logger = logging.getLogger(__name__)

# Pools are keyed by id(running_loop). RQ workers (jobs/pipeline_job.py)
# call asyncio.new_event_loop() per job, so the module-global pool that
# worked for the FastAPI server would bind to the first job's loop and
# every subsequent job would hit "Event loop is closed" on every query.
# Symptom in prod: every `agent.budget_check_failed` log line carried
# error="Event loop is closed" → budget checks silently bypassed.
# Holding one pool per running loop is the standard asyncpg-with-RQ
# pattern; entries for dead loops just leak (small, dict-of-dead-ints,
# trimmed at create time).
_pools: dict[int, asyncpg.Pool] = {}

PLAN_LIMITS = {
    "free": 200_000,
    "pro": 1_500_000,
    "premium": 4_000_000,
    "enterprise": 2_000_000_000,
    # Legacy plans kept so existing rows with these values don't reject in
    # set_user_plan(); these are no longer offered as new-signup targets.
    "team": 5_000_000,
    "ultra_platinum": 2_147_483_647,
    "unlimited": 2_000_000_000,
}


# ── User-facing usage buckets ────────────────────────────────────────────────
#
# The DB stores rows keyed by internal agent / tool names (orchestrator,
# scoping, exploration, reviewer, search_papers, fusion.rerank, ...). Showing
# those raw on the user's Usage page leaks implementation detail and is
# confusing. Map them down to two stages a researcher cares about:
#
#   - "Scoping"   — orchestrator routing + scoping agent (figuring out what
#                   to look for and what to ask the user)
#   - "Exploring" — exploration / smart_coding / execution / draft / reviewer
#                   agents AND their non-LLM tools (search_papers, rerank,
#                   download, deep_analysis, etc.)
#
# Anything returning `None` here is dropped from the user-facing aggregations
# entirely — chat_title, resume_summary, internal background tasks the user
# didn't initiate. The raw DB rows still exist for ops/billing audits.
_SCOPING_AGENTS = {"orchestrator", "scoping"}
_EXPLORING_AGENTS = {
    "exploration", "reviewer", "smart_coding", "execution", "draft",
    "coding", "hypothesis",
}
# Internal agents/labels to hide from the user-facing breakdown entirely.
_HIDDEN_AGENTS = {"chat_title", "resume_summary", "system", ""}


def agent_to_bucket(agent: str | None) -> str | None:
    """Map a raw agent / label name to a user-facing bucket.

    Returns "Scoping", "Exploring", or None to suppress.
    """
    a = (agent or "").strip().lower()
    if not a or a in _HIDDEN_AGENTS:
        return None
    if a in _SCOPING_AGENTS:
        return "Scoping"
    if a in _EXPLORING_AGENTS:
        return "Exploring"
    # Unknown agent: default to Exploring rather than hiding so we don't
    # accidentally drop new agents from the cost picture. If a name is
    # background-only it should be added to _HIDDEN_AGENTS explicitly.
    return "Exploring"


# User-facing labels for raw tool names. Mirrors the chat-bar label set in
# frontend/extension/media/main.js (`_TOOL_ACTIONS`) so the Usage page
# speaks the same language. Tools not in this map fall through with their
# original name — easier to spot new internal tools we forgot to label.
_TOOL_LABELS = {
    "search_papers":       "Searching papers",
    "download_and_read":   "Downloading paper",
    "deep_analysis":       "Analyzing paper",
    "deep_analysis_batch": "Analyzing papers",
    "write_instructions":  "Writing experimental plan",
    "finalize_scope":      "Locking in scope",
    "ask_user_batch":      "Asking you a question",
    "ask_user":            "Asking you a question",
    "read_doc":            "Reading doc",
    "read_url":            "Reading URL",
    "search_datasets":     "Searching datasets",
    "read_file":           "Reading file",
    "list_files":          "Listing files",
    "write_file":          "Writing file",
    "write_file_binary":   "Downloading paper",
    "grep_file":           "Searching file",
    "bash":                "Running command",
    "run_code":            "Running code",
    # Internal plumbing the user shouldn't see in tool stats.
    "plan":                None,
    "plan_update":         None,
    "finish":              None,
    "chat":                None,
    "read_memory":         None,
    "write_memory":        None,
    "route_to_agent":      None,
    "run_continuation":    None,
}


def tool_to_label(tool_name: str | None) -> str | None:
    """Translate an internal tool name to a user-facing label.

    Returns None for tools we don't surface (plan/plan_update/finish/etc).
    Unknown tools pass through unchanged so we notice + add a label.
    """
    if tool_name is None:
        return None
    key = str(tool_name).strip()
    if not key:
        return None
    if key in _TOOL_LABELS:
        return _TOOL_LABELS[key]
    return key


async def get_pool() -> asyncpg.Pool:
    """Return the connection pool bound to the CURRENT running event loop.

    Creates one lazily if this loop doesn't have one yet. Also trims
    entries whose loops have since closed (so the dict doesn't grow
    unbounded as RQ workers churn through jobs).
    """
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    pool = _pools.get(loop_id)
    if pool is not None and not pool._closed:  # type: ignore[attr-defined]
        return pool
    # Trim dead entries — loops that are no longer running. Cheap, runs
    # only on pool-creation path.
    for stale_id, stale_pool in list(_pools.items()):
        if getattr(stale_pool, "_closed", False) or stale_id == loop_id:
            _pools.pop(stale_id, None)
    s = get_settings()
    pool = await asyncpg.create_pool(s.database_url, min_size=2, max_size=10)
    _pools[loop_id] = pool
    return pool


async def close_pool() -> None:
    """Shutdown the pool bound to the current running loop.

    Called on FastAPI app teardown. RQ jobs don't call this — their loop
    just gets garbage-collected and the next job creates a fresh pool.
    """
    loop = asyncio.get_running_loop()
    pool = _pools.pop(id(loop), None)
    if pool is not None:
        try:
            await pool.close()
        except Exception:
            logger.exception("close_pool: pool.close() failed")


def _row_to_dict(row: asyncpg.Record | None) -> dict | None:
    """Convert asyncpg Record to dict, stringifying UUIDs and datetimes for JSON."""
    if row is None:
        return None
    d = dict(row)
    for k, v in d.items():
        if isinstance(v, uuid.UUID):
            d[k] = str(v)
        elif isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


# ── User CRUD ─────────────────────────────────────────────────────────────────

async def create_user_from_clerk(
    clerk_id: str, email: str, name: str = "", avatar_url: str = "",
    organization: str = "",
) -> dict:
    """Create or update a user from Clerk data. Handles duplicate emails gracefully."""
    pool = await get_pool()

    # Check if user already exists by email
    existing = await get_user_by_email(email)
    if existing:
        updates = {"clerk_id": clerk_id}
        if name and not existing.get("name"):
            updates["name"] = name
        if avatar_url and not existing.get("avatar_url"):
            updates["avatar_url"] = avatar_url
        if organization and not existing.get("organization"):
            updates["organization"] = organization

        set_clauses = ", ".join(f"{k} = ${i+2}" for i, k in enumerate(updates))
        values = [existing["id"]] + list(updates.values())
        async with pool.acquire() as conn:
            await conn.execute(
                f"UPDATE users SET {set_clauses} WHERE id = $1",
                *values,
            )
        existing.update(updates)
        return existing

    user_id = str(uuid.uuid4())
    async with pool.acquire() as conn:
        # New signups auto-start their 14-day free trial. They stay on
        # Free limits — the trial is purely a time window, not a credit
        # boost. After 14 days the quota gate trips with `trial_expired`
        # and they must upgrade to Pro/Premium.
        row = await conn.fetchrow(
            """INSERT INTO users (id, clerk_id, email, name, avatar_url,
                                  organization, plan, tokens_used, tokens_limit,
                                  email_verified,
                                  analyses_limit, web_searches_limit,
                                  trial_started_at, trial_ends_at, sub_status)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                       4, 10, now(), now() + INTERVAL '14 days', 'trialing')
               RETURNING *""",
            uuid.UUID(user_id), clerk_id, email, name, avatar_url, organization,
            "free", 0, PLAN_LIMITS["free"], False,
        )
    return _row_to_dict(row)


async def get_user_by_clerk_id(clerk_id: str) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE clerk_id = $1", clerk_id)
    return _row_to_dict(row)


async def get_user_by_email(email: str) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE email = $1", email)
    return _row_to_dict(row)


async def get_user_by_id(user_id: str) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE id = $1", uuid.UUID(user_id))
    return _row_to_dict(row)


async def update_user(user_id: str, **fields) -> dict | None:
    if not fields:
        return await get_user_by_id(user_id)
    pool = await get_pool()
    set_clauses = ", ".join(f"{k} = ${i+2}" for i, k in enumerate(fields))
    values = [uuid.UUID(user_id)] + list(fields.values())
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"UPDATE users SET {set_clauses} WHERE id = $1 RETURNING *",  # noqa: S608
            *values,
        )
    return _row_to_dict(row)


async def delete_user(user_id: str) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM users WHERE id = $1", uuid.UUID(user_id))


async def purge_user_redis_data(user_id: str) -> dict:
    """Delete all Redis keys tied to a user: instance bindings + session blobs.

    Keys cleaned:
      - user:{user_id}:instance:*:session      (instance → session_id pointers)
      - session:{sid}:*                        (runtime, events, pipeline state, etc.)
    Returns counts for telemetry.
    """
    from core.redis_client import get_redis

    r = await get_redis()

    instance_keys: list[str] = []
    async for key in r.scan_iter(match=f"user:{user_id}:instance:*:session", count=100):
        instance_keys.append(key)

    session_ids: list[str] = []
    if instance_keys:
        vals = await r.mget(*instance_keys)
        session_ids = [v for v in vals if v]

    session_keys_deleted = 0
    for sid in session_ids:
        batch: list[str] = []
        async for k in r.scan_iter(match=f"session:{sid}:*", count=100):
            batch.append(k)
            if len(batch) >= 500:
                session_keys_deleted += await r.delete(*batch)
                batch = []
        if batch:
            session_keys_deleted += await r.delete(*batch)

    instance_keys_deleted = 0
    if instance_keys:
        instance_keys_deleted = await r.delete(*instance_keys)

    return {
        "instance_bindings": instance_keys_deleted,
        "sessions": len(session_ids),
        "session_keys": session_keys_deleted,
    }


async def update_user_plan(user_id: str, plan: str) -> dict | None:
    if plan not in PLAN_LIMITS:
        raise ValueError(f"Invalid plan: {plan}. Must be one of {list(PLAN_LIMITS.keys())}")
    return await update_user(user_id, plan=plan, tokens_limit=PLAN_LIMITS[plan])


# ── Extension Tokens ──────────────────────────────────────────────────────────

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


EXT_TOKEN_TTL_DAYS = 90


async def create_ext_token(user_id: str, name: str = "default") -> dict:
    """Generate a new extension token. Returns plaintext token + expires_at (shown once).

    Same-name rotation: if any active (non-revoked, non-expired) tokens exist
    for this user with the same `name`, they are revoked atomically before
    the new one is created. This stops the dashboard from filling up with N
    tokens all called "default" — only the most recent one with each name
    stays usable. Telling apart active sessions on multiple machines should
    be done via different names ("laptop", "desktop", etc.).
    """
    token = f"nw_ext_{secrets.token_urlsafe(32)}"
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            rotated = await conn.execute(
                """UPDATE ext_tokens
                      SET revoked = true
                    WHERE user_id = $1
                      AND name = $2
                      AND revoked = false
                      AND (expires_at IS NULL OR expires_at > NOW())""",
                uuid.UUID(user_id), name,
            )
            row = await conn.fetchrow(
                """INSERT INTO ext_tokens (user_id, token_hash, name, expires_at)
                   VALUES ($1, $2, $3, NOW() + ($4 || ' days')::interval)
                   RETURNING expires_at""",
                uuid.UUID(user_id), _hash_token(token), name, str(EXT_TOKEN_TTL_DAYS),
            )
    # Result like "UPDATE <n>" — best-effort parse; surfaced so the route can
    # tell the user "we rotated 3 prior tokens named 'default'."
    try:
        rotated_count = int(rotated.split()[-1])
    except (ValueError, IndexError):
        rotated_count = 0
    return {
        "token": token,
        "expires_at": row["expires_at"].isoformat(),
        "rotated_count": rotated_count,
    }


async def verify_ext_token(token: str) -> dict | None:
    """Verify an extension token. Returns user dict or None.

    Rejects tokens that are revoked OR past their expires_at.
    """
    token_hash = _hash_token(token)
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, user_id, revoked, expires_at, created_at
               FROM ext_tokens
               WHERE token_hash = $1""",
            token_hash,
        )
        if not row or row["revoked"]:
            return None
        if row["expires_at"] is not None:
            import datetime as _dt
            if row["expires_at"] < _dt.datetime.now(_dt.timezone.utc):
                return None

        # Per-user revoke floor (set on account-deletion). Rejects any token
        # created before the floor even if its DB row still exists — defense
        # against stale caches and against a re-registered user reusing a
        # stolen pre-deletion token.
        from core.auth import is_ext_token_below_floor
        created_ts = int(row["created_at"].timestamp()) if row["created_at"] else 0
        if await is_ext_token_below_floor(str(row["user_id"]), created_ts):
            return None

        # Update last_used_at
        await conn.execute(
            "UPDATE ext_tokens SET last_used_at = now() WHERE id = $1",
            row["id"],
        )

    return await get_user_by_id(str(row["user_id"]))


async def list_ext_tokens(user_id: str) -> list[dict]:
    """Non-revoked, non-expired tokens for the dashboard."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, name, created_at, last_used_at, expires_at, revoked
               FROM ext_tokens
               WHERE user_id = $1
                 AND revoked = false
                 AND (expires_at IS NULL OR expires_at > NOW())
               ORDER BY created_at DESC""",
            uuid.UUID(user_id),
        )
    return [_row_to_dict(r) for r in rows]


async def purge_expired_ext_tokens() -> int:
    """Hard-delete tokens past their expires_at. Safe to run on a schedule."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM ext_tokens WHERE expires_at IS NOT NULL AND expires_at < NOW()",
        )
    # Result is like "DELETE <count>"
    try:
        return int(result.split()[-1])
    except (ValueError, IndexError):
        return 0


async def revoke_ext_token(token_id: str, user_id: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE ext_tokens SET revoked = true WHERE id = $1 AND user_id = $2",
            uuid.UUID(token_id), uuid.UUID(user_id),
        )
    return result != "UPDATE 0"


# ── Token Usage Tracking ──────────────────────────────────────────────────────

async def log_token_usage(
    user_id: str, session_id: str, agent: str, model: str,
    input_tokens: int = 0, output_tokens: int = 0,
) -> None:
    # Insert the raw row and bump users.tokens_used atomically. Previously these
    # two statements ran in separate autocommits, so a task cancellation (WS
    # drop, worker restart) between them left rows without a matching counter
    # bump. That caused the counter to drift low vs SUM(token_usage). A single
    # transaction makes it all-or-nothing and kills the drift at its source.
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO token_usage (user_id, session_id, agent, model, input_tokens, output_tokens)
                   VALUES ($1, $2, $3, $4, $5, $6)""",
                uuid.UUID(user_id), session_id, agent, model, input_tokens, output_tokens,
            )
            total = input_tokens + output_tokens
            if total > 0:
                await conn.execute(
                    "SELECT increment_tokens_used($1, $2)",
                    uuid.UUID(user_id), total,
                )


async def reconcile_tokens_used(user_id: str | None = None) -> dict:
    """Rebuild users.tokens_used from the authoritative token_usage table.

    Safe to run anytime — idempotent and transactional. Use when a plan
    migration or incident has left the counter out of sync with the raw
    per-call rows. Returns a summary dict for observability.

    Args:
        user_id: if provided, reconcile only this user; otherwise all users.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if user_id:
                uid = uuid.UUID(user_id)
                before = await conn.fetchval(
                    "SELECT tokens_used FROM users WHERE id = $1", uid,
                )
                true_total = await conn.fetchval(
                    "SELECT COALESCE(SUM(input_tokens + output_tokens), 0)::int FROM token_usage WHERE user_id = $1",
                    uid,
                )
                await conn.execute(
                    "UPDATE users SET tokens_used = $2 WHERE id = $1 AND tokens_used IS DISTINCT FROM $2",
                    uid, true_total,
                )
                return {
                    "user_id": str(uid),
                    "before": before,
                    "after": true_total,
                    "changed": before != true_total,
                }
            result = await conn.execute(
                """
                UPDATE users u
                   SET tokens_used = COALESCE(t.s, 0)
                  FROM (
                      SELECT user_id, SUM(input_tokens + output_tokens)::int AS s
                        FROM token_usage
                       GROUP BY user_id
                  ) t
                 WHERE u.id = t.user_id
                   AND u.tokens_used IS DISTINCT FROM COALESCE(t.s, 0)
                """
            )
            # asyncpg returns e.g. "UPDATE 4"
            try:
                changed = int(result.rsplit(" ", 1)[-1])
            except Exception:
                changed = -1
            return {"user_id": None, "changed_rows": changed}


async def get_user_usage(user_id: str) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT tokens_used, tokens_limit FROM users WHERE id = $1",
            uuid.UUID(user_id),
        )
    if not row:
        return {"tokens_used": 0, "tokens_limit": 0, "remaining": 0}
    return {
        "tokens_used": row["tokens_used"],
        "tokens_limit": row["tokens_limit"],
        "remaining": max(0, row["tokens_limit"] - row["tokens_used"]),
    }


async def get_usage_events(user_id: str, limit: int = 50, offset: int = 0) -> dict:
    """Paginated raw token_usage rows for the Usage page table.

    Each row's `agent` field is mapped to a user-facing bucket
    (`Scoping` / `Exploring`); rows whose agent maps to None
    (chat_title, resume_summary, etc.) are filtered out so the user
    only sees calls they initiated. Pagination counts also reflect the
    filter so the page-count footer matches what's shown.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        # Pull a wider page than `limit` because the bucket mapper may
        # drop some rows; widen by 2x and trim post-filter. Cheap query
        # — token_usage is small.
        rows = await conn.fetch(
            """SELECT id, session_id, agent, model,
                      input_tokens, output_tokens,
                      (input_tokens + output_tokens) AS total_tokens,
                      created_at
               FROM token_usage
               WHERE user_id = $1
               ORDER BY created_at DESC
               LIMIT $2 OFFSET $3""",
            uuid.UUID(user_id), limit * 3, offset,
        )
        # Compute the visible-event total by counting only rows whose
        # agent maps to a user-facing bucket. Postgres has no easy
        # way to express the same Python mapping, so we fetch all
        # distinct agents + their counts, sum the visible ones.
        agent_counts = await conn.fetch(
            """SELECT agent, COUNT(*)::int AS n
               FROM token_usage
               WHERE user_id = $1
               GROUP BY agent""",
            uuid.UUID(user_id),
        )
    visible_total = sum(
        r["n"] for r in agent_counts if agent_to_bucket(r["agent"]) is not None
    )
    visible_rows = []
    for r in rows:
        bucket = agent_to_bucket(r["agent"])
        if bucket is None:
            continue
        visible_rows.append({
            "id": str(r["id"]),
            "session_id": r["session_id"],
            "agent": bucket,
            "model": r["model"],
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "total_tokens": r["total_tokens"],
            "created_at": r["created_at"].isoformat(),
        })
        if len(visible_rows) >= limit:
            break
    return {
        "events": visible_rows,
        "total": visible_total,
        "limit": limit,
        "offset": offset,
    }


async def get_usage_timeseries(user_id: str, days: int = 30) -> list[dict]:
    """Daily usage grouped by user-facing stage for the stacked chart.

    Same bucketing as `get_usage_breakdown` — internal agent names are
    mapped to Scoping / Exploring; hidden internal calls are excluded.
    Two internal agents firing on the same day collapse into one row
    per (day, bucket).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DATE_TRUNC('day', created_at)::date AS day,
                      agent,
                      SUM(input_tokens + output_tokens)::int AS tokens,
                      COUNT(*)::int AS calls
               FROM token_usage
               WHERE user_id = $1
                 AND created_at >= NOW() - ($2::int || ' days')::interval
               GROUP BY day, agent
               ORDER BY day""",
            uuid.UUID(user_id), days,
        )
    # Re-aggregate by (day, bucket).
    grouped: dict[tuple[str, str], dict] = {}
    for r in rows:
        bucket = agent_to_bucket(r["agent"])
        if bucket is None:
            continue
        date_iso = r["day"].isoformat()
        key = (date_iso, bucket)
        if key not in grouped:
            grouped[key] = {"date": date_iso, "agent": bucket, "tokens": 0, "calls": 0}
        grouped[key]["tokens"] += r["tokens"]
        grouped[key]["calls"] += r["calls"]
    # Sort by date ascending so the stacked chart renders left-to-right.
    return sorted(grouped.values(), key=lambda x: x["date"])


async def get_usage_breakdown(user_id: str) -> list[dict]:
    """Get token usage grouped by user-facing stage + model.

    Rolls up internal agent names (orchestrator/scoping/exploration/etc.)
    into the two stages the user cares about: Scoping and Exploring.
    Hidden internal calls (chat_title, resume_summary) are excluded.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT agent, model,
                      SUM(input_tokens)::int AS input_tokens,
                      SUM(output_tokens)::int AS output_tokens,
                      COUNT(*)::int AS calls
               FROM token_usage
               WHERE user_id = $1
               GROUP BY agent, model""",
            uuid.UUID(user_id),
        )
    # Re-aggregate by (bucket, model): two internal agents may collapse
    # into the same bucket (e.g. orchestrator + scoping → "Scoping"), so
    # we sum their token counts and call counts.
    grouped: dict[tuple[str, str], dict] = {}
    for r in rows:
        bucket = agent_to_bucket(r["agent"])
        if bucket is None:
            continue
        key = (bucket, r["model"])
        if key not in grouped:
            grouped[key] = {
                "agent": bucket,
                "model": r["model"],
                "input_tokens": 0,
                "output_tokens": 0,
                "calls": 0,
            }
        grouped[key]["input_tokens"] += r["input_tokens"]
        grouped[key]["output_tokens"] += r["output_tokens"]
        grouped[key]["calls"] += r["calls"]
    # Stable order: highest-token rows first.
    return sorted(
        grouped.values(),
        key=lambda x: -(x["input_tokens"] + x["output_tokens"]),
    )


# ── Tool Call Tracking ───────────────────────────────────────────────────────

async def log_tool_call(
    user_id: str,
    session_id: str,
    agent: str,
    tool_name: str,
    duration_ms: int = 0,
    status: str = "ok",
    error: str | None = None,
) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO tool_calls
                 (user_id, session_id, agent, tool_name, duration_ms, status, error)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            uuid.UUID(user_id), session_id, agent, tool_name,
            int(duration_ms), status, error,
        )


async def get_tool_usage_breakdown(user_id: str) -> list[dict]:
    """Get tool-call counts + total time grouped by user-facing stage and
    tool label.

    `agent` is mapped to the Scoping/Exploring bucket; `tool_name` is
    mapped to a user-friendly label (mirroring the chat-bar labels).
    Internal plumbing tools (plan / finish / chat / route_to_agent /
    memory) are dropped — the user has no use for those rows.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT agent, tool_name,
                      COUNT(*)::int AS calls,
                      SUM(duration_ms)::bigint AS total_duration_ms,
                      COUNT(*) FILTER (WHERE status = 'error')::int AS errors
               FROM tool_calls
               WHERE user_id = $1
               GROUP BY agent, tool_name
               ORDER BY calls DESC""",
            uuid.UUID(user_id),
        )
    grouped: dict[tuple[str, str], dict] = {}
    for r in rows:
        bucket = agent_to_bucket(r["agent"])
        if bucket is None:
            continue
        label = tool_to_label(r["tool_name"])
        if label is None:
            continue
        key = (bucket, label)
        if key not in grouped:
            grouped[key] = {
                "agent": bucket,
                "tool_name": label,
                "calls": 0,
                "total_duration_ms": 0,
                "errors": 0,
            }
        grouped[key]["calls"] += r["calls"]
        grouped[key]["total_duration_ms"] += int(r["total_duration_ms"] or 0)
        grouped[key]["errors"] += r["errors"]
    return sorted(grouped.values(), key=lambda x: -x["calls"])


async def check_quota(user_id: str) -> bool:
    usage = await get_user_usage(user_id)
    return usage["remaining"] > 0


async def get_user_activity(user_id: str, days: int = 371) -> list[dict]:
    """Per-day activity counts for the past `days` days (default ~53 weeks).

    Returns rows of {date: 'YYYY-MM-DD', count: int} for days with activity.
    Frontend fills in zero-days for the full calendar grid.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DATE_TRUNC('day', created_at)::date AS day,
                      COUNT(*)::int AS count
               FROM token_usage
               WHERE user_id = $1
                 AND created_at >= NOW() - ($2::int || ' days')::interval
               GROUP BY day
               ORDER BY day""",
            uuid.UUID(user_id), days,
        )
    return [{"date": r["day"].isoformat(), "count": r["count"]} for r in rows]
