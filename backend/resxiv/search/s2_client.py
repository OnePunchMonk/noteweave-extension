"""
search/s2_client.py
===================
Semantic Scholar API client.

Maps S2 responses to the canonical Paper schema.
Applies hard filters inline so the deduplicator receives only qualifying papers.

API docs: https://api.semanticscholar.org/api-docs/graph
Rate limits: 1 req/s unauthenticated, 10 req/s with API key.
"""

from __future__ import annotations

import logging
import time
import datetime
from typing import List, Optional

logger = logging.getLogger(__name__)

import requests

from .config import FilterConfig
from .models import Paper


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_S2_SEARCH_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
_S2_FIELDS = (
    "paperId,title,abstract,year,authors,citationCount,"
    "externalIds,openAccessPdf,isOpenAccess,venue,publicationDate"
)
_REQUEST_TIMEOUT = 30    # seconds per request
_RATE_LIMIT_DELAY = 1.1  # seconds between requests (1 TPS safe limit)


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def search(
    query: str,
    api_key: str,
    filters: FilterConfig,
    limit: int = 20,
) -> List[Paper]:
    """
    Search Semantic Scholar for a single query string.

    Args:
        query:   Search query text.
        api_key: Semantic Scholar API key (empty string = unauthenticated).
        filters: Hard filter config.
        limit:   Max results to fetch (API caps at 100 per call).

    Returns:
        List of Paper objects that PASS all hard filters.
        Papers that fail are still returned but with passed_filters=False
        so the pipeline can log them.
    """
    raw_papers = _fetch(query, api_key, min(limit, 100))
    papers = [_to_paper(p) for p in raw_papers]
    _apply_filters(papers, filters)
    return papers


# ---------------------------------------------------------------------------
# Internal: API call
# ---------------------------------------------------------------------------

def _fetch(query: str, api_key: str, limit: int) -> list:
    """Paginate S2 search API and return raw result dicts."""
    headers = {}
    if api_key:
        headers["x-api-key"] = api_key

    params = {
        "query": query,
        "fields": _S2_FIELDS,
        "limit": min(limit, 100),
        "offset": 0,
    }

    results = []
    while len(results) < limit:
        # Retry with exponential backoff on 429
        resp = None
        for attempt in range(4):
            try:
                resp = requests.get(
                    _S2_SEARCH_URL,
                    params=params,
                    headers=headers,
                    timeout=_REQUEST_TIMEOUT,
                )
                if resp.status_code == 429:
                    wait = (2 ** attempt) * 2  # 2, 4, 8, 16 seconds
                    logger.warning(f"S2 rate limited (429), waiting {wait}s (attempt {attempt+1}/4)")
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                break
            except requests.HTTPError:
                if resp and resp.status_code == 403:
                    logger.error("S2 API key invalid (403). Using unauthenticated mode.")
                    headers.pop("x-api-key", None)
                    time.sleep(2)
                    continue
                raise
        else:
            # All retries failed
            logger.error(f"S2 search failed after 4 retries for query: {params.get('query', '')}")
            break

        if resp is None or resp.status_code != 200:
            break

        data = resp.json()
        batch = data.get("data", [])
        if not batch:
            break

        results.extend(batch)
        total = data.get("total", 0)
        if len(results) >= total or len(results) >= limit:
            break

        params["offset"] += len(batch)
        time.sleep(_RATE_LIMIT_DELAY)

    return results[:limit]


# ---------------------------------------------------------------------------
# Internal: mapping
# ---------------------------------------------------------------------------

def _to_paper(raw: dict) -> Paper:
    """Map a raw S2 result dict to a canonical Paper."""
    external_ids = raw.get("externalIds") or {}
    arxiv_id = external_ids.get("ArXiv")
    doi = external_ids.get("DOI")

    # PDF URL: prefer open access PDF
    oa_pdf = raw.get("openAccessPdf") or {}
    pdf_url = oa_pdf.get("url") or None

    # Paper URL: construct S2 URL from paperId
    paper_id = raw.get("paperId", "")
    s2_url = f"https://www.semanticscholar.org/paper/{paper_id}" if paper_id else None

    # Authors: list of name strings
    authors_raw = raw.get("authors") or []
    authors = [a.get("name", "") for a in authors_raw if a.get("name")]

    # Year
    year: Optional[int] = raw.get("year")
    if year is None:
        pub_date = raw.get("publicationDate") or ""
        if pub_date:
            try:
                year = int(pub_date[:4])
            except ValueError:
                pass

    return Paper(
        paper_id=f"s2:{paper_id}",
        title=(raw.get("title") or "").strip(),
        abstract=(raw.get("abstract") or "").strip(),
        source="semantic_scholar",
        arxiv_id=arxiv_id,
        doi=doi,
        url=s2_url,
        pdf_url=pdf_url,
        authors=authors,
        year=year,
        venue=(raw.get("venue") or "").strip(),
        citation_count=raw.get("citationCount") or 0,
        open_access=bool(raw.get("isOpenAccess", False)) or bool(arxiv_id) or bool(oa_pdf.get("url")),
    )


# ---------------------------------------------------------------------------
# Internal: hard filters
# ---------------------------------------------------------------------------

def _apply_filters(papers: List[Paper], filters: FilterConfig) -> None:
    """
    Mutate papers in-place: set passed_filters=False and filter_reason for failures.
    Does NOT remove papers so the caller can log what was filtered.
    """
    cutoff_year = _cutoff_year(filters.max_age_months)

    for p in papers:
        reasons = []

        # Abstract required
        if filters.require_abstract and not p.abstract:
            reasons.append("no_abstract")

        # Open access — papers with arxiv_id are always open access
        if filters.require_open_access and not p.open_access and not p.arxiv_id:
            reasons.append("not_open_access")

        # Age filter — bypass if highly cited
        if p.year is not None and p.year < cutoff_year:
            if p.citation_count < filters.high_citation_threshold:
                reasons.append(f"too_old:{p.year}")

        # Title must exist
        if not p.title:
            reasons.append("no_title")

        if reasons:
            p.passed_filters = False
            p.filter_reason = ",".join(reasons)
        else:
            p.passed_filters = True


def _cutoff_year(max_age_months: int) -> int:
    """Compute the earliest acceptable publication year."""
    now = datetime.datetime.now()
    cutoff = now - datetime.timedelta(days=max_age_months * 30.44)
    return cutoff.year
