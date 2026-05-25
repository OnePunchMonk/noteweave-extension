"""Live VC dashboard server.

Single FastAPI process that:
  - Runs the metrics SQL against noteweave + umami_db on demand
  - Caches results for 5 minutes
  - Serves the HTML with values injected as a JSON island the client reads
  - Exposes /api/refresh to bust the cache (wired to the Refresh button)

Run:  python scripts/vc_dashboard_server.py
Port: 7777
"""
from __future__ import annotations

import os
import time
import json
import asyncio
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path

import asyncpg
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, JSONResponse, Response as RawResponse


def _json_default(o):
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    raise TypeError(f"not serializable: {type(o)}")


def _json_response(payload, headers=None):
    body = json.dumps(payload, default=_json_default).encode()
    return RawResponse(
        content=body,
        media_type="application/json",
        headers=headers or {},
    )

HERE = Path(__file__).resolve().parent.parent
HTML_PATH = HERE / "noteweave_vc_dashboard.html"

NW_DSN = "postgresql://noteweave:noteweave_pass_2024@localhost:5432/noteweave"
UMAMI_DSN = "postgresql://umami:umami_local_2026@localhost:5432/umami_db"

# Hard-coded internal exclude list — these accounts are founders / team / pilot.
INTERNAL_PATTERNS = ['%sanyam%', '%paridhi%', '%yashwardhan%', '%aradhya%', '%ritesh%', '%periphery%']

# Umami website IDs (resolved once at startup from `website` table by name)
WEBSITES = {
    "marketing": "d869f94c-70bf-4ef9-8e98-78ee991babe9",
    "webapp":    "a17ad855-c66c-4b75-a0ad-49c9829d5696",
    "extension": "c7b77948-fee9-4a45-9984-e20cff184bfb",
}

CACHE: dict = {"data": None, "ts": 0.0}
CACHE_TTL = 300  # 5 minutes

app = FastAPI()


async def _fetch_nw(pool: asyncpg.Pool) -> dict:
    """All metrics that come from the main noteweave DB. External users only."""
    async with pool.acquire() as c:
        # Build the internal-id set once (CTE-style) inside each query — keep
        # them independent so a column rename in one query doesn't blow up the rest.
        ex = "id NOT IN (SELECT id FROM users WHERE " \
             "name ILIKE ANY($1) OR email ILIKE ANY($1))"
        ex_uid = "user_id NOT IN (SELECT id FROM users WHERE " \
                 "name ILIKE ANY($1) OR email ILIKE ANY($1))"

        users = await c.fetchrow(f"""
            SELECT
              count(*) FILTER (WHERE {ex}) AS total,
              count(*) FILTER (WHERE plan!='free' AND {ex}) AS paid,
              count(*) FILTER (WHERE plan='free' AND {ex}) AS free,
              count(*) FILTER (WHERE plan='premium' AND {ex}) AS premium,
              count(*) FILTER (WHERE plan='pro' AND {ex}) AS pro,
              count(*) FILTER (WHERE plan='ultra_platinum' AND {ex}) AS ultra
            FROM users
        """, INTERNAL_PATTERNS)

        au = await c.fetchrow(f"""
            SELECT
              (SELECT count(DISTINCT user_id) FROM token_usage
                WHERE created_at > now()-interval '1 day' AND {ex_uid}) AS dau,
              (SELECT count(DISTINCT user_id) FROM token_usage
                WHERE created_at > now()-interval '7 days' AND {ex_uid}) AS wau,
              (SELECT count(DISTINCT user_id) FROM token_usage
                WHERE created_at > now()-interval '30 days' AND {ex_uid}) AS mau,
              (SELECT count(DISTINCT user_id) FROM token_usage
                WHERE {ex_uid}) AS ever_active
        """, INTERNAL_PATTERNS)

        tokens = await c.fetchrow(f"""
            SELECT
              sum(input_tokens+output_tokens) AS total,
              sum(input_tokens+output_tokens) FILTER (WHERE created_at > now()-interval '30 days') AS d30,
              sum(input_tokens+output_tokens) FILTER (WHERE created_at > now()-interval '7 days') AS d7,
              count(*) AS calls_total,
              count(*) FILTER (WHERE created_at > now()-interval '30 days') AS calls_30d,
              count(DISTINCT session_id) AS sessions,
              count(DISTINCT session_id) FILTER (WHERE created_at > now()-interval '30 days') AS sessions_30d
            FROM token_usage WHERE {ex_uid}
        """, INTERNAL_PATTERNS)

        # Signups daily (last 30d) — used for bar chart
        signups_daily = await c.fetch(f"""
            SELECT date_trunc('day', created_at)::date AS d, count(*) AS c
            FROM users
            WHERE created_at > now()-interval '30 days' AND {ex}
            GROUP BY 1 ORDER BY 1
        """, INTERNAL_PATTERNS)

        cumulative = await c.fetch(f"""
            WITH wks AS (
              SELECT date_trunc('week', created_at)::date wk, count(*) c
              FROM users WHERE {ex}
              GROUP BY 1
            )
            SELECT wk, c, sum(c) OVER (ORDER BY wk) AS cumulative
            FROM wks ORDER BY wk
        """, INTERNAL_PATTERNS)

        tokens_daily = await c.fetch(f"""
            SELECT date_trunc('day', created_at)::date d,
                   sum(input_tokens+output_tokens) tokens
            FROM token_usage
            WHERE created_at > now()-interval '30 days' AND {ex_uid}
            GROUP BY 1 ORDER BY 1
        """, INTERNAL_PATTERNS)

        # Rolling WAU per day (30d)
        wau_rolling = await c.fetch(f"""
            WITH days AS (SELECT generate_series(
              date_trunc('day', now())-interval '29 days',
              date_trunc('day', now()), '1 day')::date d)
            SELECT d::text AS d,
              (SELECT count(DISTINCT user_id) FROM token_usage
                WHERE {ex_uid}
                AND created_at >= d - interval '6 days'
                AND created_at < d + interval '1 day') AS wau
            FROM days ORDER BY d
        """, INTERNAL_PATTERNS)

        dau_daily = await c.fetch(f"""
            SELECT date_trunc('day', created_at)::date d, count(DISTINCT user_id) dau
            FROM token_usage
            WHERE created_at > now()-interval '30 days' AND {ex_uid}
            GROUP BY 1 ORDER BY 1
        """, INTERNAL_PATTERNS)

        # Activation buckets
        buckets = await c.fetchrow(f"""
            WITH last_use AS (
              SELECT u.id, (SELECT max(created_at) FROM token_usage t WHERE t.user_id=u.id) AS m
              FROM users u WHERE u.{ex}
            )
            SELECT
              count(*) FILTER (WHERE m IS NULL) AS never_used,
              count(*) FILTER (WHERE m > now()-interval '7 days') AS active_7d,
              count(*) FILTER (WHERE m <= now()-interval '7 days'
                               AND m > now()-interval '30 days') AS active_30d,
              count(*) FILTER (WHERE m <= now()-interval '30 days') AS dormant
            FROM last_use
        """, INTERNAL_PATTERNS)

        agents = await c.fetch(f"""
            SELECT agent, count(*) calls, sum(input_tokens+output_tokens) tokens
            FROM token_usage WHERE {ex_uid}
            GROUP BY 1 ORDER BY tokens DESC NULLS LAST LIMIT 10
        """, INTERNAL_PATTERNS)

        # Revenue (dedup by Razorpay payment.entity.id)
        revenue = await c.fetchrow(f"""
            WITH paid AS (
              SELECT DISTINCT ON (b.payload->'payload'->'payment'->'entity'->>'id')
                b.created_at,
                COALESCE((b.payload->'payload'->'payment'->'entity'->>'amount')::numeric,0) AS paise,
                b.user_id
              FROM billing_events b
              WHERE event_type IN ('payment.captured','subscription.charged','order.paid',
                                   'oneoff.verified','invoice.paid','payment.verified')
                AND b.payload->'payload'->'payment'->'entity'->>'id' IS NOT NULL
                AND (b.user_id IS NULL OR b.{ex_uid})
              ORDER BY b.payload->'payload'->'payment'->'entity'->>'id', b.created_at
            )
            SELECT
              ROUND(sum(paise)/100,2) AS inr_alltime,
              ROUND(sum(paise) FILTER (WHERE created_at > now()-interval '30 days')/100,2) AS inr_30d,
              count(*) AS paying_users
            FROM paid
        """, INTERNAL_PATTERNS)

        # MRR — sum the most recent active sub charge per sub_id
        mrr = await c.fetchrow(f"""
            WITH latest AS (
              SELECT DISTINCT ON (b.payload->'payload'->'subscription'->'entity'->>'id')
                b.payload->'payload'->'subscription'->'entity'->>'id' sub_id,
                b.payload->'payload'->'subscription'->'entity'->>'status' status,
                COALESCE((b.payload->'payload'->'payment'->'entity'->>'amount')::numeric,0) paise,
                b.user_id
              FROM billing_events b
              WHERE event_type='subscription.charged'
              ORDER BY b.payload->'payload'->'subscription'->'entity'->>'id', b.created_at DESC
            )
            SELECT
              count(*) FILTER (WHERE status='active'
                AND (user_id IS NULL OR {ex_uid})) AS active_subs,
              ROUND(sum(paise) FILTER (WHERE status='active'
                AND (user_id IS NULL OR {ex_uid}))/100,2) AS mrr_inr
            FROM latest
        """, INTERNAL_PATTERNS)

        # D7 retention of users old enough to measure
        retention = await c.fetchrow(f"""
            WITH cohort AS (
              SELECT u.id, u.created_at,
                (SELECT count(*) FROM token_usage t
                  WHERE t.user_id=u.id
                  AND t.created_at > u.created_at + interval '7 days') AS late
              FROM users u
              WHERE u.created_at < now()-interval '7 days' AND u.{ex}
            )
            SELECT count(*) AS cohort, count(*) FILTER (WHERE late>0) AS retained,
              ROUND(100.0*count(*) FILTER (WHERE late>0)/NULLIF(count(*),0),1) AS d7_pct
            FROM cohort
        """, INTERNAL_PATTERNS)

        # Signups: of last-30d cohort, how many ever used / used in last 7d
        activation = await c.fetchrow(f"""
            SELECT
              count(*) AS signups_30d,
              count(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM token_usage t WHERE t.user_id=u.id)) AS ever_used,
              count(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM token_usage t WHERE t.user_id=u.id
                AND t.created_at > now()-interval '7 days')) AS used_7d
            FROM users u
            WHERE u.created_at > now()-interval '30 days' AND u.{ex}
        """, INTERNAL_PATTERNS)

    return {
        "users": dict(users),
        "active": dict(au),
        "tokens": {k: int(v or 0) for k, v in dict(tokens).items()},
        "signups_daily": [{"d": r["d"].isoformat(), "c": r["c"]} for r in signups_daily],
        "cumulative": [{"wk": r["wk"].isoformat(), "c": r["c"], "cum": r["cumulative"]} for r in cumulative],
        "tokens_daily": [{"d": r["d"].isoformat(), "t": int(r["tokens"] or 0)} for r in tokens_daily],
        "wau_rolling": [{"d": r["d"], "wau": r["wau"]} for r in wau_rolling],
        "dau_daily": [{"d": r["d"].isoformat(), "dau": r["dau"]} for r in dau_daily],
        "buckets": dict(buckets),
        "agents": [{"name": r["agent"], "calls": r["calls"], "tokens": int(r["tokens"] or 0)} for r in agents],
        "revenue": {k: float(v or 0) if "inr" in k else int(v or 0) for k, v in dict(revenue).items()},
        "mrr": {k: float(v or 0) if k == "mrr_inr" else int(v or 0) for k, v in dict(mrr).items()},
        "retention": dict(retention),
        "activation": dict(activation),
    }


async def _fetch_umami(pool: asyncpg.Pool) -> dict:
    """All metrics from the umami analytics DB."""
    mkt, ext, web = WEBSITES["marketing"], WEBSITES["extension"], WEBSITES["webapp"]
    async with pool.acquire() as c:
        mkt_totals = await c.fetchrow("""
            SELECT
              count(DISTINCT session_id) FILTER (WHERE created_at > now()-interval '30 days') AS v30,
              count(DISTINCT session_id) FILTER (WHERE created_at > now()-interval '7 days') AS v7,
              count(*) FILTER (WHERE created_at > now()-interval '30 days') AS pv30
            FROM website_event WHERE website_id=$1
        """, mkt)

        mkt_daily = await c.fetch("""
            SELECT date_trunc('day', created_at)::date d,
                   count(DISTINCT session_id) v, count(*) pv
            FROM website_event WHERE website_id=$1 AND created_at > now()-interval '30 days'
            GROUP BY 1 ORDER BY 1
        """, mkt)

        referrers = await c.fetch("""
            SELECT COALESCE(NULLIF(referrer_domain,''),'(direct)') ref,
                   count(DISTINCT session_id) v
            FROM website_event WHERE website_id=$1 AND created_at > now()-interval '30 days'
            GROUP BY 1 ORDER BY 2 DESC LIMIT 10
        """, mkt)

        countries = await c.fetch("""
            SELECT country, count(DISTINCT session_id) v
            FROM session WHERE website_id=$1 AND created_at > now()-interval '30 days'
              AND country IS NOT NULL
            GROUP BY 1 ORDER BY 2 DESC LIMIT 10
        """, mkt)

        devices = await c.fetch("""
            SELECT COALESCE(device,'unknown') dev, count(*) c
            FROM session WHERE website_id=$1 AND created_at > now()-interval '30 days'
            GROUP BY 1 ORDER BY 2 DESC
        """, mkt)

        pages = await c.fetch("""
            SELECT url_path,
                   count(*) views,
                   count(DISTINCT session_id) visitors
            FROM website_event WHERE website_id=$1 AND created_at > now()-interval '30 days'
            GROUP BY 1 ORDER BY views DESC LIMIT 10
        """, mkt)

        # Extension — count unique installs, not per-event heartbeats
        ext_funnel = await c.fetchrow("""
            SELECT
              (SELECT count(DISTINCT distinct_id) FROM session
                WHERE website_id=$1 AND distinct_id IS NOT NULL) AS unique_installs,
              (SELECT count(DISTINCT session_id) FROM website_event
                WHERE website_id=$1 AND url_path='/login_success'
                AND created_at > now()-interval '30 days') AS logins,
              (SELECT count(DISTINCT session_id) FROM website_event
                WHERE website_id=$1 AND url_path='/pipeline_completed'
                AND created_at > now()-interval '30 days') AS pipelines,
              (SELECT count(DISTINCT session_id) FROM website_event
                WHERE website_id=$1 AND url_path='/command_invoked'
                AND created_at > now()-interval '30 days') AS commands
        """, ext)

        ext_daily = await c.fetch("""
            SELECT date_trunc('day', created_at)::date d,
                   count(DISTINCT session_id) sess, count(*) ev
            FROM website_event WHERE website_id=$1 AND created_at > now()-interval '30 days'
            GROUP BY 1 ORDER BY 1
        """, ext)

    return {
        "mkt_totals": dict(mkt_totals),
        "mkt_daily": [{"d": r["d"].isoformat(), "v": r["v"], "pv": r["pv"]} for r in mkt_daily],
        "referrers": [{"ref": r["ref"], "v": r["v"]} for r in referrers],
        "countries": [{"c": r["country"], "v": r["v"]} for r in countries],
        "devices": [{"dev": r["dev"], "c": r["c"]} for r in devices],
        "pages": [{"path": r["url_path"], "views": r["views"], "visitors": r["visitors"]} for r in pages],
        "ext_funnel": dict(ext_funnel),
        "ext_daily": [{"d": r["d"].isoformat(), "sess": r["sess"], "ev": r["ev"]} for r in ext_daily],
    }


async def get_metrics(force: bool = False) -> dict:
    now = time.time()
    if not force and CACHE["data"] and (now - CACHE["ts"]) < CACHE_TTL:
        return CACHE["data"]

    nw_pool = await asyncpg.create_pool(NW_DSN, min_size=1, max_size=2)
    um_pool = await asyncpg.create_pool(UMAMI_DSN, min_size=1, max_size=2)
    try:
        nw, um = await asyncio.gather(_fetch_nw(nw_pool), _fetch_umami(um_pool))
    finally:
        await nw_pool.close()
        await um_pool.close()

    CACHE["data"] = {
        "noteweave": nw,
        "umami": um,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "cache_ttl_s": CACHE_TTL,
    }
    CACHE["ts"] = now
    return CACHE["data"]


@app.get("/api/metrics")
async def api_metrics(refresh: int = 0):
    data = await get_metrics(force=bool(refresh))
    age = int(time.time() - CACHE["ts"])
    return _json_response(data, headers={"X-Cache-Age-Seconds": str(age)})


@app.get("/api/refresh")
async def api_refresh():
    data = await get_metrics(force=True)
    return _json_response({"ok": True, "generated_at": data["generated_at"]})


@app.get("/", response_class=HTMLResponse)
async def index():
    html = HTML_PATH.read_text(encoding="utf-8")
    return HTMLResponse(html)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=7777, log_level="info")
