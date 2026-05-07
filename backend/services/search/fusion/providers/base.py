"""
services/search/fusion/providers/base.py — Shared context object for providers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class SearchContext:
    """Normalized inputs for a single provider call.

    Providers read only what they need — e.g. bioRxiv uses `query` + `hints`
    (category slugs) + `year_*`; OpenAlex uses `query` + `open_access_only`
    + `year_*` + `sort`.
    """

    query: str = ""
    keywords: list[str] = field(default_factory=list)   # OR-combined
    sort: str = "relevance"                             # relevance|latest|top_cited|new
    per_provider: int = 10
    page: int = 1

    # Year filter (inclusive on both ends, either can be None)
    year_from: Optional[int] = None
    year_to: Optional[int] = None

    # OpenAlex-only filters, ignored by providers that don't support them
    open_access_only: bool = False
    fulltext_only: bool = False

    # Pill-scoped hints per provider (arxiv codes, medrxiv category names, ...).
    # E.g. for arxiv: ["cs.AI", "cs.LG"]; for biorxiv: ["bioinformatics"].
    hints: list[str] = field(default_factory=list)

    # Venue/conference filter hint (free-text name, e.g. "NeurIPS", "CVPR 2023").
    # Providers that support venue-biased search (S2) append this to the query.
    venue: Optional[str] = None

    # Extra per-call metadata (caller may stash anything)
    meta: dict[str, Any] = field(default_factory=dict)
