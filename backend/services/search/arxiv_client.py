"""
search/arxiv_client.py
======================
ArXiv API client (uses the official `arxiv` Python library).

Maps arxiv results to the canonical Paper schema so the deduplicator
and reranker treat them identically to S2 results.

All arXiv papers are open access by definition.
"""

from __future__ import annotations

import datetime
import time
from typing import List

from .config import FilterConfig
from .models import Paper


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_REQUEST_DELAY = 3.0   # arXiv ToS: 3 seconds between requests


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def search(
    query: str,
    filters: FilterConfig,
    limit: int = 20,
) -> List[Paper]:
    """
    Search arXiv for a single query string.

    Uses the arxiv Python library (pip install arxiv).
    All returned papers pass the open_access filter (arXiv = always open).

    Args:
        query:   Search query text.
        filters: Hard filter config.
        limit:   Max results to fetch.

    Returns:
        List of Paper objects with passed_filters set correctly.
    """
    import arxiv  # deferred import so missing lib gives a clear error

    client = arxiv.Client(
        page_size=min(limit, 100),
        delay_seconds=_REQUEST_DELAY,
        num_retries=3,
    )

    search_obj = arxiv.Search(
        query=query,
        max_results=limit,
        sort_by=arxiv.SortCriterion.Relevance,
    )

    papers = []
    for result in client.results(search_obj):
        paper = _to_paper(result)
        papers.append(paper)

    _apply_filters(papers, filters)
    return papers


# ---------------------------------------------------------------------------
# Internal: mapping
# ---------------------------------------------------------------------------

def _to_paper(result) -> Paper:
    """Map an arxiv.Result object to a canonical Paper."""
    arxiv_id = result.get_short_id()  # e.g. "2401.12345v2" → strip version
    arxiv_id_clean = arxiv_id.split("v")[0]

    authors = [a.name for a in result.authors]

    year: int | None = None
    if result.published:
        year = result.published.year

    pdf_url = result.pdf_url  # direct PDF link
    abstract_url = result.entry_id  # abstract page

    return Paper(
        paper_id=f"arxiv:{arxiv_id_clean}",
        title=result.title.strip(),
        abstract=result.summary.strip(),
        source="arxiv",
        arxiv_id=arxiv_id_clean,
        doi=result.doi or None,
        url=abstract_url,
        pdf_url=pdf_url,
        authors=authors,
        year=year,
        venue=_venue_from_comment(result.comment or ""),
        citation_count=0,   # arXiv API does not provide citation counts
        open_access=True,   # arXiv is always open access
    )


def _venue_from_comment(comment: str) -> str:
    """
    arXiv papers often list venue in the comment field, e.g.
    "Accepted at NeurIPS 2024". Return as-is; downstream can parse if needed.
    """
    return comment.strip()[:200] if comment else ""


# ---------------------------------------------------------------------------
# Internal: hard filters
# ---------------------------------------------------------------------------

def _apply_filters(papers: List[Paper], filters: FilterConfig) -> None:
    """
    Mutate papers in-place: set passed_filters / filter_reason.
    """
    cutoff_year = _cutoff_year(filters.max_age_months)

    for p in papers:
        reasons = []

        if filters.require_abstract and not p.abstract:
            reasons.append("no_abstract")

        # arXiv is always open access — skip that filter

        # Age filter — arxiv papers have no citation count, so age filter
        # applies strictly (no bypass for highly cited)
        if p.year is not None and p.year < cutoff_year:
            reasons.append(f"too_old:{p.year}")

        if not p.title:
            reasons.append("no_title")

        if reasons:
            p.passed_filters = False
            p.filter_reason = ",".join(reasons)
        else:
            p.passed_filters = True


def _cutoff_year(max_age_months: int) -> int:
    now = datetime.datetime.now()
    cutoff = now - datetime.timedelta(days=max_age_months * 30.44)
    return cutoff.year
