"""FDA drug-approval document search via openFDA.

We query openFDA's `/drug/drugsfda.json` endpoint to discover NDA/BLA
applications matching a free-text query, then surface each application's
labeled documents (drug labels, approval letters, medical reviews) as
fetchable Paper-shape rows.

openFDA endpoint: https://api.fda.gov/drug/drugsfda.json
Docs: https://open.fda.gov/apis/drug/drugsfda/

PDFs live at https://www.accessdata.fda.gov/drugsatfda_docs/... — plain
nginx, no Cloudflare, server-side fetchable. Some legacy URLs use http://
which we upgrade to https://.

Rate limits: 240 req/min / 1000/day without API key, 240/min / 120k/day
with key. We send `api_key` if `FDA_API_KEY` env var is set.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

import httpx

log = logging.getLogger(__name__)

_API_BASE = "https://api.fda.gov/drug/drugsfda.json"
_TIMEOUT_S = 12.0
_DEFAULT_LIMIT = 10
_MAX_LIMIT = 30


def _api_key() -> str | None:
    return (os.environ.get("FDA_API_KEY") or "").strip() or None


def _safe_query(q: str) -> str:
    """openFDA's Lucene-ish syntax needs quotes around multi-word phrases.
    For single-token queries (e.g. 'Ozempic') the bare form works."""
    q = q.strip()
    if not q:
        return ""
    # If user already used a fielded search (`field:value`), pass through.
    if ":" in q:
        return q
    if " " in q:
        return f'"{q}"'
    return q


def _normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    # Some openFDA URLs have raw spaces — encode them.
    return url.replace(" ", "%20")


def _submission_year(submission: dict) -> int | None:
    raw = submission.get("submission_status_date") or ""
    m = re.match(r"^(\d{4})", str(raw))
    return int(m.group(1)) if m else None


def _result_to_papers(result: dict, query: str) -> list[dict]:
    """Flatten one drugsfda result into one Paper-shape row per uploaded doc.
    Skips submissions with no application_docs."""
    app_no = result.get("application_number") or ""
    sponsor = (result.get("sponsor_name") or "").strip()
    products = result.get("products") or []
    brand = ""
    generic = ""
    if products:
        p0 = products[0]
        brand = (p0.get("brand_name") or "").strip()
        active = (p0.get("active_ingredients") or [{}])[0]
        generic = (active.get("name") or "").strip()
    drug_label = brand or generic or app_no

    out: list[dict] = []
    for sub in result.get("submissions") or []:
        sub_year = _submission_year(sub)
        sub_no = sub.get("submission_number") or ""
        sub_type = sub.get("submission_type") or ""
        for doc in sub.get("application_docs") or []:
            url = _normalize_url(doc.get("url"))
            if not url or not url.lower().endswith(".pdf"):
                continue
            doc_type = (doc.get("type") or "Doc").strip()
            title = f"{drug_label} ({app_no}, sub {sub_no}, {sub_type}) — {doc_type}"
            abstract = (
                f"FDA {sub_type or 'submission'} {sub_no} for {drug_label} "
                f"({app_no}); sponsor: {sponsor or 'n/a'}."
            )
            out.append({
                "title": title,
                "authors": [sponsor] if sponsor else [],
                "year": sub_year,
                "abstract": abstract,
                "doi": None,
                "arxiv_id": None,
                "venue": "FDA",
                "source": "fda",
                "paperclip_source": "fda",
                "document_id": f"fda:{app_no}:{sub_no}:{doc_type}",
                "url": url,
                "pdf_url": url,
                "citation_count": 0,
                "score": None,
            })
    return out


async def search_fda(
    query: str,
    *,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict]:
    """Search openFDA for drug-approval documents matching `query`. Returns
    Paper-shape dicts (one per uploaded PDF — multiple per drug). Errors
    return [] — never raises.
    """
    if not query or not query.strip():
        return []
    limit = max(1, min(_MAX_LIMIT, int(limit) or _DEFAULT_LIMIT))
    safe = _safe_query(query)
    if not safe:
        return []

    params: dict[str, Any] = {
        "search": safe,
        "limit": limit,
    }
    key = _api_key()
    if key:
        params["api_key"] = key

    import time as _t
    t0 = _t.monotonic()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            resp = await client.get(_API_BASE, params=params)
    except Exception as e:
        log.warning("fda.search q=%r request failed: %s: %s", query[:80], type(e).__name__, e)
        return []
    if resp.status_code != 200:
        log.info("fda.search q=%r → HTTP %d", query[:80], resp.status_code)
        return []
    try:
        data = resp.json() or {}
    except Exception:
        log.warning("fda.search q=%r → json decode failed", query[:80])
        return []

    results = data.get("results") or []
    papers: list[dict] = []
    seen: set[str] = set()
    for r in results:
        for p in _result_to_papers(r, query):
            doc_id = p.get("document_id") or ""
            if doc_id in seen:
                continue
            seen.add(doc_id)
            papers.append(p)
    elapsed_ms = int((_t.monotonic() - t0) * 1000)
    log.info("fda.search q=%r → %d papers in %dms", query[:80], len(papers), elapsed_ms)
    return papers


async def fanout_fda(plans: list[dict]) -> list[dict]:
    if not plans:
        return []
    coros = [
        search_fda(
            (p.get("query") or "").strip(),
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
            log.warning("fda plan failed: %s", sub)
            continue
        raw_total += len(sub)
        for p in sub:
            doc_id = p.get("document_id") or ""
            if doc_id in seen:
                continue
            seen.add(doc_id)
            out.append(p)
    log.info("fda.fanout plans=%d raw_total=%d merged=%d", len(plans), raw_total, len(out))
    return out
