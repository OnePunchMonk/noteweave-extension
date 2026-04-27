"""
core/database.py — Async PostgreSQL client (asyncpg) for user management,
ext tokens, and usage tracking.

Replaces Supabase with direct local PostgreSQL.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime

import asyncpg

from core.config import get_settings

_pool: asyncpg.Pool | None = None

PLAN_LIMITS = {
    "free": 100_000,
    "pro": 1_000_000,
    "team": 5_000_000,
}


async def get_pool() -> asyncpg.Pool:
    """Return (and lazily create) the global connection pool."""
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = await asyncpg.create_pool(s.database_url, min_size=2, max_size=10)
    return _pool


async def close_pool() -> None:
    """Shutdown the pool (call on app teardown)."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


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
        row = await conn.fetchrow(
            """INSERT INTO users (id, clerk_id, email, name, avatar_url, organization, plan, tokens_used, tokens_limit, email_verified)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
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
            """SELECT id, user_id, revoked, expires_at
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
    """Paginated raw token_usage rows for the Usage page table."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, session_id, agent, model,
                      input_tokens, output_tokens,
                      (input_tokens + output_tokens) AS total_tokens,
                      created_at
               FROM token_usage
               WHERE user_id = $1
               ORDER BY created_at DESC
               LIMIT $2 OFFSET $3""",
            uuid.UUID(user_id), limit, offset,
        )
        total = await conn.fetchval(
            "SELECT COUNT(*) FROM token_usage WHERE user_id = $1",
            uuid.UUID(user_id),
        )
    return {
        "events": [
            {
                "id": str(r["id"]),
                "session_id": r["session_id"],
                "agent": r["agent"],
                "model": r["model"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "total_tokens": r["total_tokens"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
        "total": total or 0,
        "limit": limit,
        "offset": offset,
    }


async def get_usage_timeseries(user_id: str, days: int = 30) -> list[dict]:
    """Daily usage grouped by agent for the stacked chart on the Usage page."""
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
    return [
        {
            "date": r["day"].isoformat(),
            "agent": r["agent"],
            "tokens": r["tokens"],
            "calls": r["calls"],
        }
        for r in rows
    ]


async def get_usage_breakdown(user_id: str) -> list[dict]:
    """Get token usage grouped by agent and model."""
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
    return [_row_to_dict(r) for r in rows]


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
    """Get tool-call counts + total time grouped by agent and tool_name.

    Separate from token usage: tools don't always burn LLM tokens
    (embedding rerank, S2/arXiv search, downloads) but still cost time.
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
    return [
        {
            "agent": r["agent"],
            "tool_name": r["tool_name"],
            "calls": r["calls"],
            "total_duration_ms": int(r["total_duration_ms"] or 0),
            "errors": r["errors"],
        }
        for r in rows
    ]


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
