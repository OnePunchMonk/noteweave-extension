"""
search/openalex_client.py
=========================
OpenAlex API client (https://api.openalex.org).

OpenAlex indexes ~250 M scholarly works, all open metadata.
No API key required — we pass a mailto for the "polite pool"
(higher rate limits, no throttling under normal usage).

Maps results to the canonical Paper schema.
"""

from __future__ import annotations

import json
import time
from typing import List, Optional

import requests

from .models import Paper


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_BASE_URL        = "https://api.openalex.org/works"
_POLITE_MAILTO   = "resxiv-benchmark@example.com"   # enables polite pool
_REQUEST_TIMEOUT = 30
_RATE_LIMIT_DELAY = 0.15   # polite pool limit

# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def generate_oa_subqueries(query: str, openai_api_key: str) -> List[str]:
    """
    Use gpt-5.4-nano to split a research query into 4 short, focused
    sub-queries for OpenAlex phrase matching.  Falls back to [query] on error.
    """
    try:
        from openai import OpenAI  # lazy import — only needed for OA path
        client = OpenAI(api_key=openai_api_key)
        resp = client.chat.completions.create(
            model="gpt-5.4-nano",
            temperature=0,
            response_format={"type": "json_object"},
            messages=[{
                "role": "user",
                "content": (
                    "Split this research query into 4 short sub-queries for OpenAlex search. "
                    "Each sub-query should cover a different aspect. "
                    "Use double-quoted phrases (2-3 words) for key terms so OpenAlex matches them exactly. "
                    "Keep each sub-query short (under 5 words total) so it finds real papers. "
                    f'Return JSON: {{"queries": ["q1","q2","q3","q4"]}}.\n\nQuery: {query}'
                ),
            }],
        )
        qs = json.loads(resp.choices[0].message.content).get("queries", [])
        qs = [q for q in qs if q and q.strip()]
        if qs:
            return qs
    except Exception:
        pass
    return [query]


def search(
    query: str,
    limit: int = 50,
    require_abstract: bool = True,
    openai_api_key: Optional[str] = None,
) -> List[Paper]:
    """
    Search OpenAlex works.

    When `openai_api_key` is provided, the query is first decomposed by an
    LLM into 4 targeted sub-queries with phrase-quoted terms (which give
    far better precision on OpenAlex than plain BM25).  Results from all
    sub-queries are merged, deduped, and returned up to `limit`.

    Without an API key the raw query is sent directly.

    Args:
        query:           Free-text search string.
        limit:           Max results to return (API page_size cap = 200).
        require_abstract: Skip papers with no reconstructed abstract.
        openai_api_key:  If provided, use LLM sub-query decomposition.

    Returns:
        List of Paper objects.
    """
    if openai_api_key:
        sub_queries = generate_oa_subqueries(query, openai_api_key)
        per_sub = max(limit // len(sub_queries), 10)
    else:
        sub_queries = [query]
        per_sub = limit

    seen_ids: set = set()
    papers: List[Paper] = []

    for sq in sub_queries:
        raw_results = _fetch_one(sq, per_sub)
        for raw in raw_results:
            p = _to_paper(raw)
            if require_abstract and not p.abstract:
                continue
            key = p.arxiv_id or (p.title or "").lower().strip()
            if not key or key in seen_ids:
                continue
            seen_ids.add(key)
            papers.append(p)
            if len(papers) >= limit:
                return papers
        time.sleep(_RATE_LIMIT_DELAY)

    return papers


def _fetch_one(search_query: str, limit: int) -> List[dict]:
    """Single raw API call to OpenAlex /works with the given search string."""
    params: dict = {
        "search": search_query,
        "per-page": min(limit, 200),
        "select": (
            "id,doi,title,display_name,abstract_inverted_index,"
            "authorships,publication_year,primary_location,"
            "cited_by_count,open_access,ids"
        ),
        "mailto": _POLITE_MAILTO,
    }
    try:
        resp = requests.get(
            _BASE_URL,
            params=params,
            timeout=_REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json().get("results", [])
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Internal: mapping
# ---------------------------------------------------------------------------

def _to_paper(raw: dict) -> Paper:
    """Map a raw OpenAlex Work dict to a canonical Paper."""

    # IDs
    openalex_id = raw.get("id", "")                        # e.g. "https://openalex.org/W123"
    short_id    = openalex_id.rsplit("/", 1)[-1]           # "W123"
    doi         = raw.get("doi") or None
    if doi:
        doi = doi.replace("https://doi.org/", "").strip()

    # ArXiv ID from ids.arxiv field
    ids_block  = raw.get("ids") or {}
    arxiv_raw  = ids_block.get("arxiv") or ""
    arxiv_id: Optional[str] = None
    if arxiv_raw:
        # "https://arxiv.org/abs/2401.12345" → "2401.12345"
        arxiv_id = arxiv_raw.split("arxiv.org/abs/")[-1].strip()

    # Title
    title = (raw.get("display_name") or raw.get("title") or "").strip()

    # Abstract — OpenAlex stores it as an inverted index; reconstruct
    abstract = _reconstruct_abstract(raw.get("abstract_inverted_index") or {})

    # Authors
    authorships = raw.get("authorships") or []
    authors = [
        a.get("author", {}).get("display_name", "")
        for a in authorships
        if a.get("author", {}).get("display_name")
    ]

    # Year
    year: Optional[int] = raw.get("publication_year")

    # Venue
    primary_loc = raw.get("primary_location") or {}
    source      = primary_loc.get("source") or {}
    venue       = (source.get("display_name") or "").strip()

    # URL — prefer DOI landing page, else OpenAlex abstract page
    url = f"https://doi.org/{doi}" if doi else openalex_id

    # Open access
    oa_block   = raw.get("open_access") or {}
    open_access = bool(oa_block.get("is_oa", False)) or bool(arxiv_id)

    # Citation count
    citation_count = raw.get("cited_by_count") or 0

    return Paper(
        paper_id=f"openalex:{short_id}",
        title=title,
        abstract=abstract,
        source="openalex",
        arxiv_id=arxiv_id,
        doi=doi,
        url=url,
        pdf_url=None,
        authors=authors,
        year=year,
        venue=venue,
        citation_count=citation_count,
        open_access=open_access,
    )


def _reconstruct_abstract(inverted_index: dict) -> str:
    """
    OpenAlex stores abstracts as {word: [position, ...]} dicts.
    Reconstruct to a plain string.
    """
    if not inverted_index:
        return ""
    # Build position→word map
    pos_word: dict[int, str] = {}
    for word, positions in inverted_index.items():
        for pos in positions:
            pos_word[pos] = word
    if not pos_word:
        return ""
    return " ".join(pos_word[i] for i in sorted(pos_word))
