"""
services/search/fusion/crawler.py — bioRxiv + medRxiv incremental crawler.

Runs as an RQ job on a cron schedule. For each server it:
  1. Reads `papers.crawl_state.cursor_date` (last successfully ingested date).
  2. Fetches /details/<server>/<start_date>/<today> from the public API,
     paging via the numeric cursor.
  3. UPSERTs each row into `papers.<server>` by DOI.
  4. Advances `cursor_date` to the max(date) seen.

API docs:
  - https://api.biorxiv.org/
  - https://api.medrxiv.org/   (identical shape)

Endpoint shape:
  https://api.biorxiv.org/details/biorxiv/<start>/<end>/<cursor>
    → {"collection": [{...paper...}], "messages": [{"count": N, "cursor": "100", "total": T}]}
  Cursor is the integer offset; next page = cursor + 100.

Idempotent: running twice on the same window re-UPSERTs the same rows.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Optional

import httpx

from services.search.fusion.db import get_papers_pool

logger = logging.getLogger(__name__)

_BASE = {
    "biorxiv": "https://api.biorxiv.org",
    "medrxiv": "https://api.medrxiv.org",
}
_PAGE_SIZE = 100
_HTTP_TIMEOUT = 60.0
_MAX_PAGES_PER_RUN = 500  # hard cap so a stuck crawler can't run forever


async def _fetch_page(
    server: str, start: str, end: str, cursor: int
) -> tuple[list[dict], Optional[int], Optional[int]]:
    """Fetch one page. Returns (rows, next_cursor, total_available)."""
    url = f"{_BASE[server]}/details/{server}/{start}/{end}/{cursor}"
    async with httpx.AsyncClient(
        timeout=_HTTP_TIMEOUT,
        headers={
            "Accept": "application/json",
            "User-Agent": "Noteweave/0.3 (+mailto:contact@noteweave.io)",
        },
    ) as client:
        r = await client.get(url)
        r.raise_for_status()
        data = r.json()

    rows = [x for x in (data.get("collection") or []) if isinstance(x, dict)]
    messages = data.get("messages") or []
    total = None
    next_cursor: Optional[int] = None
    if messages and isinstance(messages[0], dict):
        try:
            total = int(messages[0].get("total") or 0)
        except (TypeError, ValueError):
            total = None
    # next-page cursor: current + page size, stop when we've seen all
    if total is not None and cursor + _PAGE_SIZE < total:
        next_cursor = cursor + _PAGE_SIZE
    elif not rows:
        next_cursor = None
    else:
        # If API didn't report `total`, advance until we get an empty page.
        next_cursor = cursor + _PAGE_SIZE if len(rows) >= _PAGE_SIZE else None
    return rows, next_cursor, total


def _parse_date(s: Any) -> Optional[date]:
    if isinstance(s, date):
        return s
    if not isinstance(s, str):
        return None
    s = s.strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _coerce_row(row: dict, server: str) -> dict:
    """Normalize an API row to DB column names."""
    return {
        "doi": (row.get("doi") or "").strip(),
        "title": (row.get("title") or "").strip(),
        "authors": row.get("authors") or "",
        "author_corresponding": row.get("author_corresponding") or "",
        "author_corresponding_institution": row.get("author_corresponding_institution") or "",
        "date": _parse_date(row.get("date")),
        "version": row.get("version") or "",
        "type": row.get("type") or "",
        "category": row.get("category") or "",
        "server": "bioRxiv" if server == "biorxiv" else "medRxiv",
        "abstract": row.get("abstract") or "",
        "license": row.get("license") or "",
        "published": row.get("published") or "",
        "funder": row.get("funder") or "",
    }


async def _upsert_batch(server: str, rows: list[dict]) -> int:
    """UPSERT rows by DOI. Returns number of rows written."""
    if not rows:
        return 0
    table = f"papers.{server}"
    pool = await get_papers_pool()
    ingested = 0
    sql = f"""
        INSERT INTO {table} (
            doi, title, authors, author_corresponding, author_corresponding_institution,
            date, version, type, category, server, abstract, license, published, funder,
            fetch_date
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, CURRENT_TIMESTAMP
        )
        ON CONFLICT (doi) DO UPDATE SET
            title = EXCLUDED.title,
            authors = EXCLUDED.authors,
            author_corresponding = EXCLUDED.author_corresponding,
            author_corresponding_institution = EXCLUDED.author_corresponding_institution,
            date = EXCLUDED.date,
            version = EXCLUDED.version,
            type = EXCLUDED.type,
            category = EXCLUDED.category,
            abstract = EXCLUDED.abstract,
            license = EXCLUDED.license,
            published = EXCLUDED.published,
            funder = EXCLUDED.funder,
            updated_at = CURRENT_TIMESTAMP,
            fetch_date = CURRENT_TIMESTAMP
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            for r in rows:
                if not r["doi"] or not r["title"] or not r["date"]:
                    continue
                try:
                    await conn.execute(
                        sql,
                        r["doi"], r["title"], r["authors"],
                        r["author_corresponding"], r["author_corresponding_institution"],
                        r["date"], r["version"], r["type"], r["category"],
                        r["server"], r["abstract"], r["license"], r["published"], r["funder"],
                    )
                    ingested += 1
                except Exception as e:
                    logger.warning("[crawler:%s] upsert failed for doi=%s: %s",
                                   server, r["doi"], e)
    return ingested


async def _get_state(server: str) -> dict:
    pool = await get_papers_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT cursor_date FROM papers.crawl_state WHERE server=$1", server,
        )
    return dict(row) if row else {}


async def _set_state(server: str, *, cursor_date: date, ok: bool,
                     err: Optional[str], rows_ingested: int) -> None:
    pool = await get_papers_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE papers.crawl_state
            SET cursor_date=$2, last_run_at=now(), last_ok=$3,
                last_error=$4, rows_ingested=rows_ingested + $5
            WHERE server=$1
            """,
            server, cursor_date, ok, err, rows_ingested,
        )


async def crawl_server(server: str, *, max_days: int = 14) -> dict[str, Any]:
    """Fetch new rows for `server` from (cursor_date - 1) → today.

    We overlap by one day to catch revisions. `max_days` caps how far back
    a never-crawled / stale cursor can reach — prevents accidental 10-year
    backfills on a misconfigured cron.

    Returns a small summary dict.
    """
    if server not in _BASE:
        raise ValueError(f"unknown server: {server}")

    state = await _get_state(server)
    today = date.today()
    floor_date = today - timedelta(days=max_days)
    cursor_date: date = state.get("cursor_date") or floor_date
    start = max(cursor_date - timedelta(days=1), floor_date)
    end = today

    logger.info("[crawler:%s] fetching %s → %s", server, start, end)

    total_ingested = 0
    max_date_seen: date = start
    pages = 0
    cursor = 0
    try:
        while pages < _MAX_PAGES_PER_RUN:
            rows_raw, next_cursor, total = await _fetch_page(server, start.isoformat(), end.isoformat(), cursor)
            if not rows_raw:
                break
            coerced = [_coerce_row(r, server) for r in rows_raw]
            # Track max date in this page (coerced dates are already `date` objs)
            for r in coerced:
                d = r.get("date")
                if isinstance(d, date) and d > max_date_seen:
                    max_date_seen = d
            n = await _upsert_batch(server, coerced)
            total_ingested += n
            pages += 1
            logger.info(
                "[crawler:%s] page %d: fetched %d, upserted %d (cursor=%d, total=%s)",
                server, pages, len(rows_raw), n, cursor, total,
            )
            if next_cursor is None:
                break
            cursor = next_cursor
    except Exception as e:
        logger.exception("[crawler:%s] failed", server)
        await _set_state(
            server, cursor_date=max(cursor_date, max_date_seen),
            ok=False, err=f"{type(e).__name__}: {e}"[:512], rows_ingested=total_ingested,
        )
        return {"server": server, "ok": False, "error": str(e), "ingested": total_ingested}

    # Never regress cursor_date: if this run fetched nothing (API down, no
    # new papers), keep the old cursor so we retry the same window next time.
    new_cursor = max(cursor_date, max_date_seen) if total_ingested > 0 else cursor_date
    await _set_state(
        server, cursor_date=new_cursor,
        ok=True, err=None, rows_ingested=total_ingested,
    )
    return {
        "server": server, "ok": True,
        "ingested": total_ingested,
        "pages": pages,
        "window": [start.isoformat(), end.isoformat()],
        "new_cursor": new_cursor.isoformat(),
    }


async def crawl_all(max_days: int = 14) -> list[dict[str, Any]]:
    """Run both servers in sequence (biorxiv is the bigger one)."""
    out = []
    for server in ("biorxiv", "medrxiv"):
        res = await crawl_server(server, max_days=max_days)
        out.append(res)
    return out


# ---------------------------------------------------------------------------
# RQ job entrypoint
# ---------------------------------------------------------------------------

def run_crawl_job(max_days: int = 14) -> list[dict[str, Any]]:
    """Sync entry point for RQ worker.

    Usage (from code):
        from services.search.fusion.crawler import run_crawl_job
        run_crawl_job()

    RQ invocation (see backend/jobs/schedule.py).
    """
    from core.config import apply_env
    from core.logger import configure_logging
    apply_env()
    configure_logging()
    return asyncio.run(crawl_all(max_days=max_days))


if __name__ == "__main__":
    # Manual invocation: `python -m services.search.fusion.crawler`
    import json
    out = run_crawl_job()
    print(json.dumps(out, indent=2))
