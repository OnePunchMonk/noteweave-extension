"""CVF Open Access search client.

CVPR / ICCV / ECCV / WACV all live at openaccess.thecvf.com. The site has
no API — it's static HTML — but the per-conference index is small enough
to scrape once and cache.

Cache layout:
  backend/cache/cvf/{venue}{year}.json   # {"papers": [{title, pdf_url, page_url}, ...]}

Refresh policy: lazy on first query per (venue, year); re-scrape if cache
is missing or >30 days old. ~2-5s first time per venue+year (3-5 day pages
× ~900 papers each), then instant.

ECCV pre-2024 lived on ecva.net; ECCV 2024+ moved to CVF. The dispatcher
handles the host switch.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 50
_CACHE_TTL_S = 30 * 24 * 3600  # 30 days
_TIMEOUT_S = 20.0

_CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "cvf"

# Per-venue host + URL pattern. ECCV 2024+ is on thecvf.com; older ECCV
# on ecva.net (we'll cross that when a user asks for an old ECCV).
_VENUE_HOSTS: dict[str, str] = {
    "cvpr": "https://openaccess.thecvf.com",
    "iccv": "https://openaccess.thecvf.com",
    "eccv": "https://openaccess.thecvf.com",
    "wacv": "https://openaccess.thecvf.com",
}

_PTITLE_RE = re.compile(
    r'<dt class="ptitle"[^>]*>\s*(?:<br>)?\s*<a[^>]*href="([^"]+)"[^>]*>([^<]+)</a>',
    re.IGNORECASE,
)
_DAY_RE = re.compile(r'href="(/[A-Z]+\d{4}\?day=[^"]+)"', re.IGNORECASE)


def _cache_path(venue: str, year: int) -> Path:
    return _CACHE_DIR / f"{venue.lower()}{year}.json"


def _normalize_pdf_url(host: str, html_path: str) -> str:
    """The menu pages link to /content/{VENUE}/html/foo_paper.html — the
    actual PDF lives at /content/{VENUE}/papers/foo_paper.pdf (different
    directory, .pdf extension)."""
    pdf_path = re.sub(r"_paper\.html$", "_paper.pdf", html_path)
    pdf_path = pdf_path.replace("/html/", "/papers/", 1)
    return f"{host}{pdf_path}"


def _scrape_venue_year_sync(venue: str, year: int) -> list[dict]:
    """Scrape the per-venue menu page → enumerate day pages → collect all
    paper titles + PDF URLs. Run in a thread (sync httpx)."""
    host = _VENUE_HOSTS.get(venue.lower())
    if not host:
        return []
    venue_token = venue.upper() + str(year)

    with httpx.Client(timeout=_TIMEOUT_S, follow_redirects=True) as client:
        menu_url = f"{host}/{venue_token}"
        try:
            menu = client.get(menu_url)
        except Exception as e:
            log.warning("cvf menu %s: %s", menu_url, e)
            return []
        if menu.status_code != 200:
            log.warning("cvf menu %s -> %d", menu_url, menu.status_code)
            return []

        # Try day pages first (multi-day conferences); fall back to the
        # single-page listing (older venues).
        day_paths = _DAY_RE.findall(menu.text)
        pages_to_scan: list[str]
        if day_paths:
            pages_to_scan = [f"{host}{p}" for p in day_paths]
        else:
            pages_to_scan = [menu_url]

        papers: list[dict] = []
        seen_pdfs: set[str] = set()
        for page_url in pages_to_scan:
            try:
                page = client.get(page_url)
            except Exception as e:
                log.warning("cvf day %s: %s", page_url, e)
                continue
            if page.status_code != 200:
                continue
            for html_path, title in _PTITLE_RE.findall(page.text):
                pdf_url = _normalize_pdf_url(host, html_path)
                if pdf_url in seen_pdfs:
                    continue
                seen_pdfs.add(pdf_url)
                papers.append({
                    "title": (title or "").strip(),
                    "pdf_url": pdf_url,
                    "page_url": f"{host}{html_path}",
                })
        return papers


def _load_cache(venue: str, year: int) -> list[dict] | None:
    p = _cache_path(venue, year)
    if not p.exists():
        return None
    age = time.time() - p.stat().st_mtime
    if age > _CACHE_TTL_S:
        return None
    try:
        data = json.loads(p.read_text())
        if isinstance(data, dict) and isinstance(data.get("papers"), list):
            return data["papers"]
    except Exception:
        return None
    return None


def _save_cache(venue: str, year: int, papers: list[dict]) -> None:
    p = _cache_path(venue, year)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"papers": papers, "scraped_at": int(time.time())}, indent=2))


_scrape_locks: dict[str, asyncio.Lock] = {}


async def _ensure_cache(venue: str, year: int) -> list[dict]:
    """Return the cached venue+year index, scraping if missing or stale."""
    cached = _load_cache(venue, year)
    if cached is not None:
        return cached
    key = f"{venue.lower()}{year}"
    lock = _scrape_locks.setdefault(key, asyncio.Lock())
    async with lock:
        # Re-check under the lock — another coroutine may have just scraped.
        cached = _load_cache(venue, year)
        if cached is not None:
            return cached
        loop = asyncio.get_event_loop()
        papers = await loop.run_in_executor(None, _scrape_venue_year_sync, venue, year)
        if papers:
            try:
                _save_cache(venue, year, papers)
            except Exception as e:
                log.warning("cvf cache write failed for %s: %s", key, e)
        return papers


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 2}


def _rank(papers: list[dict], query: str, limit: int) -> list[dict]:
    q_tokens = _tokenize(query)
    if not q_tokens:
        return papers[:limit]
    scored: list[tuple[int, dict]] = []
    for p in papers:
        overlap = len(_tokenize(p.get("title", "")) & q_tokens)
        if overlap == 0:
            continue
        scored.append((overlap, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:limit]]


def _paper_to_dict(p: dict, venue: str, year: int) -> dict:
    title = p.get("title", "")
    pdf_url = p.get("pdf_url")
    page_url = p.get("page_url")
    # CVF doesn't expose authors on the menu page; we leave it empty.
    return {
        "title": title.strip(),
        "authors": [],
        "year": year,
        "abstract": "",
        "doi": None,
        "arxiv_id": None,
        "venue": f"{venue.upper()} {year}",
        "source": "cvf",
        "paperclip_source": "cvf",
        "document_id": pdf_url or page_url or title,
        "url": page_url,
        "pdf_url": pdf_url,
        "citation_count": 0,
        "score": None,
    }


async def search_cvf(
    query: str,
    *,
    venue: str | None = None,
    year: int | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict]:
    """Search CVF Open Access for papers matching `query`. Requires venue+year
    (without scope we'd have to scrape the entire site). Returns []."""
    if not query or not query.strip():
        return []
    if not venue or not year:
        return []  # Need a venue+year scope to be useful.
    venue = venue.lower()
    if venue not in _VENUE_HOSTS:
        return []
    limit = max(1, min(_MAX_LIMIT, int(limit) or _DEFAULT_LIMIT))

    import time as _t
    t0 = _t.monotonic()
    try:
        papers = await _ensure_cache(venue, year)
    except Exception as e:
        log.warning(
            "cvf.search venue=%s year=%d q=%r cache_ensure failed: %s",
            venue, year, query[:80], e,
        )
        return []
    if not papers:
        log.info("cvf.search venue=%s year=%d q=%r → 0 papers (empty cache)", venue, year, query[:80])
        return []
    ranked = _rank(papers, query, limit)
    out = [_paper_to_dict(p, venue, year) for p in ranked]
    elapsed_ms = int((_t.monotonic() - t0) * 1000)
    log.info(
        "cvf.search venue=%s year=%d q=%r → %d papers in %dms",
        venue, year, query[:80], len(out), elapsed_ms,
    )
    return out


async def fanout_cvf(plans: list[dict]) -> list[dict]:
    if not plans:
        return []
    coros = [
        search_cvf(
            (p.get("query") or "").strip(),
            venue=p.get("venue"),
            year=p.get("year"),
            limit=int(p.get("limit", _DEFAULT_LIMIT)),
        )
        for p in plans
    ]
    results = await asyncio.gather(*coros, return_exceptions=True)
    out: list[dict] = []
    seen: set[str] = set()
    raw_total = 0
    for sub in results:
        if isinstance(sub, Exception):
            log.warning("cvf plan failed: %s", sub)
            continue
        raw_total += len(sub)
        for p in sub:
            doc_id = p.get("document_id") or ""
            if doc_id in seen:
                continue
            seen.add(doc_id)
            out.append(p)
    log.info("cvf.fanout plans=%d raw_total=%d merged=%d", len(plans), raw_total, len(out))
    return out
