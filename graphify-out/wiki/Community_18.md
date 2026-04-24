# Community 18

> 17 nodes

## Key Concepts

- **crawler.py** (10 connections) — `backend/services/search/fusion/crawler.py`
- **crawl_server()** (8 connections) — `backend/services/search/fusion/crawler.py`
- **_coerce_row()** (4 connections) — `backend/services/search/fusion/crawler.py`
- **crawl_all()** (4 connections) — `backend/services/search/fusion/crawler.py`
- **_fetch_page()** (3 connections) — `backend/services/search/fusion/crawler.py`
- **_upsert_batch()** (3 connections) — `backend/services/search/fusion/crawler.py`
- **run_crawl_job()** (3 connections) — `backend/services/search/fusion/crawler.py`
- **_parse_date()** (2 connections) — `backend/services/search/fusion/crawler.py`
- **_get_state()** (2 connections) — `backend/services/search/fusion/crawler.py`
- **_set_state()** (2 connections) — `backend/services/search/fusion/crawler.py`
- **services/search/fusion/crawler.py — bioRxiv + medRxiv incremental crawler.  Runs** (1 connections) — `backend/services/search/fusion/crawler.py`
- **Fetch one page. Returns (rows, next_cursor, total_available).** (1 connections) — `backend/services/search/fusion/crawler.py`
- **Normalize an API row to DB column names.** (1 connections) — `backend/services/search/fusion/crawler.py`
- **UPSERT rows by DOI. Returns number of rows written.** (1 connections) — `backend/services/search/fusion/crawler.py`
- **Fetch new rows for `server` from (cursor_date - 1) → today.      We overlap by o** (1 connections) — `backend/services/search/fusion/crawler.py`
- **Run both servers in sequence (biorxiv is the bigger one).** (1 connections) — `backend/services/search/fusion/crawler.py`
- **Sync entry point for RQ worker.      Usage (from code):         from services.se** (1 connections) — `backend/services/search/fusion/crawler.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/services/search/fusion/crawler.py`

## Audit Trail

- EXTRACTED: 48 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*