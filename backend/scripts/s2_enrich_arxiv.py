"""
S2 enrichment cron: backfill venue + citation_count for papers in the
local ES `arxiv_papers` index.

Why: the arxiv OAI-PMH harvest gives us title/abstract/authors/categories
but no citation count and limited venue data. Semantic Scholar has both.
We can't realtime-call S2 on every search query (rate-limited at 1 req/s
even with API key), so we backfill the local ES index periodically.

What it does:
  1. Query ES for papers with no `venue_enriched_at` (or stale > 90 days),
     ordered by paper recency. Newer papers are queried first because
     they're more likely to be searched.
  2. For each paper, look it up by arxiv_id on S2.
  3. Update the ES doc with `venue` (from S2's venue field), `citation_count`,
     and `venue_enriched_at` (= now).
  4. Commit in batches of 50, log progress.

Rate limit: S2 with API key = 1 req/s. We sleep 1.1s between calls to be
safe. ~3000 papers/hour, ~70k/day if run continuously. The cron runs
weekly so each cycle covers ~70k * 7 = ~500k papers worst case. With a
3M paper corpus and ~10k new per week, we converge on full coverage in
~6 weeks then maintain steady state.

Manual run:
  backend/.venv/bin/python -m scripts.s2_enrich_arxiv [--max N] [--max-age-days D]

Scheduled (recommended — every 4 hours via tmux loop):
  tmux new-session -d -s nw-s2-enrich -c <repo-root> \\
    'while true; do backend/.venv/bin/python -m scripts.s2_enrich_arxiv --max 3000; sleep 14400; done'
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import httpx  # noqa: E402
from elasticsearch import Elasticsearch  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("s2_enrich")

ES_HOST = os.environ.get("NW_ARXIV_ES_HOST", "http://localhost:9200")
ES_INDEX = os.environ.get("NW_ARXIV_ES_INDEX", "arxiv_papers")
S2_API_KEY = os.environ.get("S2_API_KEY", "")
S2_BATCH_ENDPOINT = "https://api.semanticscholar.org/graph/v1/paper/batch"
S2_FIELDS = "venue,citationCount,year,publicationVenue"
S2_BATCH_SIZE = 100  # /paper/batch supports up to 500; 100 is safer for retries
S2_RATE_DELAY_S = 1.1  # 1 req/s with key, with margin

# Refresh papers older than this — venue rarely changes but citation count
# grows. 90 days = quarterly refresh of a paper's enrichment.
DEFAULT_MAX_AGE_DAYS = 90


def es_client() -> Elasticsearch:
    return Elasticsearch(ES_HOST, request_timeout=30.0)


def find_unenriched(es: Elasticsearch, batch_size: int, max_age_days: int) -> list[dict]:
    """Return up to `batch_size` ES docs that need (re-)enrichment.

    Selection: documents missing `venue_enriched_at`, OR enriched longer
    than `max_age_days` ago. Sorted by `updated` (paper publish date) desc
    so we enrich recent papers first.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
    body = {
        "size": batch_size,
        "_source": ["arxiv_id"],
        "sort": [{"updated": {"order": "desc", "missing": "_last"}}],
        "query": {
            "bool": {
                "should": [
                    {"bool": {"must_not": {"exists": {"field": "venue_enriched_at"}}}},
                    {"range": {"venue_enriched_at": {"lt": cutoff}}},
                ],
                "minimum_should_match": 1,
            }
        },
    }
    resp = es.search(index=ES_INDEX, body=body)
    hits = (resp.get("hits") or {}).get("hits") or []
    return [{"_id": h["_id"], "arxiv_id": (h.get("_source") or {}).get("arxiv_id")} for h in hits]


def s2_lookup(arxiv_ids: list[str]) -> dict[str, dict]:
    """Look up a batch of arxiv IDs on S2. Returns {arxiv_id: s2_record}."""
    if not arxiv_ids:
        return {}

    headers = {
        "User-Agent": "Noteweave/0.3 (+mailto:contact@noteweave.io)",
        "Content-Type": "application/json",
    }
    if S2_API_KEY:
        headers["x-api-key"] = S2_API_KEY

    payload = {"ids": [f"ARXIV:{a}" for a in arxiv_ids]}

    for attempt in range(4):
        try:
            r = httpx.post(
                f"{S2_BATCH_ENDPOINT}?fields={S2_FIELDS}",
                json=payload, headers=headers, timeout=30.0,
            )
            if r.status_code == 429:
                wait = (2 ** attempt) * 2
                log.warning("[s2] 429 — sleeping %ds (attempt %d/4)", wait, attempt + 1)
                time.sleep(wait)
                continue
            if r.status_code == 404:
                # Whole batch failed — usually one bad ID poisoning the call.
                # Fall back to single lookups.
                log.info("[s2] batch 404 — falling back to single lookups")
                return _s2_single_lookups(arxiv_ids, headers)
            r.raise_for_status()
            data = r.json()
            break
        except httpx.HTTPError as e:
            log.warning("[s2] batch failed (attempt %d/4): %s", attempt + 1, e)
            time.sleep(2 ** attempt)
    else:
        log.error("[s2] batch failed after 4 retries")
        return {}

    out: dict[str, dict] = {}
    for arxiv_id, rec in zip(arxiv_ids, data or []):
        if rec is None:
            continue
        out[arxiv_id] = rec
    return out


def _s2_single_lookups(arxiv_ids: list[str], headers: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for aid in arxiv_ids:
        try:
            r = httpx.get(
                f"https://api.semanticscholar.org/graph/v1/paper/ARXIV:{aid}?fields={S2_FIELDS}",
                headers=headers, timeout=15.0,
            )
            if r.status_code == 200:
                out[aid] = r.json()
            elif r.status_code == 429:
                time.sleep(3.0)
        except Exception as e:
            log.debug("[s2] single lookup %s failed: %s", aid, e)
        time.sleep(S2_RATE_DELAY_S)
    return out


def update_es(es: Elasticsearch, doc_id: str, arxiv_id: str, s2_rec: dict) -> None:
    """Bulk-update would be more efficient but we want to log per-paper."""
    venue = s2_rec.get("venue") or None
    pub_venue = s2_rec.get("publicationVenue") or {}
    if not venue and isinstance(pub_venue, dict):
        venue = pub_venue.get("name") or None
    citation_count = s2_rec.get("citationCount") or 0

    update_doc: dict = {
        "doc": {
            "venue_enriched_at": datetime.now(timezone.utc).isoformat(),
            "citation_count": int(citation_count),
        }
    }
    if venue:
        update_doc["doc"]["venue"] = venue

    try:
        es.update(index=ES_INDEX, id=doc_id, body=update_doc)
    except Exception as e:
        log.warning("[es] update %s failed: %s", arxiv_id, e)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=3000,
                    help="Max papers to enrich this run (default 3000 = ~1h)")
    ap.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS,
                    help="Re-enrich papers older than this many days (default 90)")
    args = ap.parse_args()

    if not S2_API_KEY:
        log.warning("S2_API_KEY not set — running unauthenticated, may rate-limit aggressively")

    es = es_client()
    if not es.ping():
        log.error("ES not reachable at %s — exiting", ES_HOST)
        sys.exit(1)

    total = 0
    s2_hits = 0
    es_updated = 0
    t0 = time.monotonic()

    while total < args.max:
        remaining = args.max - total
        batch = find_unenriched(es, min(S2_BATCH_SIZE, remaining), args.max_age_days)
        if not batch:
            log.info("no more unenriched papers — exiting")
            break

        ids_with_arxiv = [(b["_id"], b["arxiv_id"]) for b in batch if b.get("arxiv_id")]
        if not ids_with_arxiv:
            break

        arxiv_ids = [a for _, a in ids_with_arxiv]
        s2_data = s2_lookup(arxiv_ids)
        for doc_id, aid in ids_with_arxiv:
            rec = s2_data.get(aid)
            if rec:
                update_es(es, doc_id, aid, rec)
                s2_hits += 1
                es_updated += 1
            else:
                # Mark as enriched-but-no-data so we don't re-query
                # immediately. Will retry on next 90-day cycle.
                try:
                    es.update(index=ES_INDEX, id=doc_id, body={
                        "doc": {
                            "venue_enriched_at": datetime.now(timezone.utc).isoformat(),
                        }
                    })
                except Exception:
                    pass

        total += len(ids_with_arxiv)
        log.info(
            "progress: %d enriched (%d S2 hits) in %.1fs",
            total, s2_hits, time.monotonic() - t0,
        )
        time.sleep(S2_RATE_DELAY_S)

    log.info(
        "done: processed=%d s2_hits=%d es_updated=%d in %.1fs",
        total, s2_hits, es_updated, time.monotonic() - t0,
    )


if __name__ == "__main__":
    main()
