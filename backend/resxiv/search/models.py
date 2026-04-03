"""
search/models.py
================
Shared data models for the search pipeline.
Every module produces and consumes these — no ad-hoc dicts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# Research Brief — the 10-pointer input to query generation
# ---------------------------------------------------------------------------

@dataclass
class ResearchBrief:
    """
    Structured representation of the 10-point research brief.
    Mirrors Stage 1 output from BENCHMARK.md §6.4.
    """
    # Core problem
    system_description: str          # 1. one-sentence system description
    primary_metric: str              # 2. metric name (e.g. "F1")
    current_value: float             # 3. current metric value
    target_value: float              # 4. target metric value
    dataset: str                     # 5. dataset / benchmark used

    # Context
    tried_so_far: str                # 6. what has been tried
    prior_results: str               # 7. results from prior attempts
    hardware: str                    # 8. hardware available
    timeline_days: int               # 9. timeline available
    failure_condition: str           # 10. failure condition

    # Optional enrichment
    current_method: str = ""         # current core method
    current_library: str = ""        # library / framework
    domain: str = ""                 # auto-inferred or provided
    falsifiable_question: str = ""   # filled by problem formulation stage

    def to_text_block(self) -> str:
        """Render brief as a human-readable text block for prompt injection."""
        lines = [
            f"System: {self.system_description}",
            f"Metric: {self.primary_metric}  |  Current: {self.current_value}  |  Target: {self.target_value}",
            f"Dataset/Benchmark: {self.dataset}",
            f"Current method: {self.current_method or 'unspecified'}",
            f"Library: {self.current_library or 'unspecified'}",
            f"What has been tried: {self.tried_so_far}",
            f"Prior results: {self.prior_results}",
            f"Hardware: {self.hardware}",
            f"Timeline: {self.timeline_days} days",
            f"Failure condition: {self.failure_condition}",
        ]
        if self.falsifiable_question:
            lines.append(f"Falsifiable question: {self.falsifiable_question}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Query — one search query produced by the LLM
# ---------------------------------------------------------------------------

@dataclass
class SearchQuery:
    """A single search query with its type label."""
    text: str
    query_type: str   # "method_improvement" | "metric_focused" | "contrarian" | "alternative" | "related"
    rationale: str = ""


# ---------------------------------------------------------------------------
# Paper — canonical paper record used throughout the pipeline
# ---------------------------------------------------------------------------

@dataclass
class Paper:
    """
    Canonical paper record. Every source client (S2, arxiv) maps to this.
    Fields intentionally nullable — not every source provides everything.
    """
    # Identity
    paper_id: str                    # Source-specific ID (e.g. "S2:abc123" or "arxiv:2401.12345")
    title: str
    abstract: str = ""

    # Provenance
    source: str = ""                 # "semantic_scholar" | "arxiv"
    arxiv_id: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    pdf_url: Optional[str] = None

    # Metadata
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: str = ""
    citation_count: int = 0

    # Flags set by filter/scorer
    open_access: bool = False
    passed_filters: bool = True
    filter_reason: str = ""          # why it was filtered (if failed)

    # Scoring
    rerank_score: Optional[float] = None      # LLM reranker score [0-10]
    rerank_rationale: str = ""

    def dedup_key(self) -> str:
        """
        Canonical key for deduplication.
        Prefers arxiv_id, then DOI, then normalised title.
        """
        if self.arxiv_id:
            return f"arxiv:{self.arxiv_id.strip()}"
        if self.doi:
            return f"doi:{self.doi.strip().lower()}"
        return f"title:{_normalise_title(self.title)}"


def _normalise_title(title: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "", title.lower())


# ---------------------------------------------------------------------------
# SearchResult — full pipeline output
# ---------------------------------------------------------------------------

@dataclass
class SearchResult:
    """Top-level output of the search pipeline."""
    brief: ResearchBrief
    queries: List[SearchQuery]
    raw_candidates: List[Paper]           # before filtering / reranking
    filtered_candidates: List[Paper]      # after hard filters
    ranked_papers: List[Paper]            # final ordered list (top_n_after_rerank)
    thin_literature: bool = False         # True if pool was too small
    thin_literature_reason: str = ""
    total_fetched: int = 0
    total_after_filter: int = 0
    total_after_dedup: int = 0


# ---------------------------------------------------------------------------
# Query Session — UUID-tracked pipeline run
# ---------------------------------------------------------------------------

@dataclass
class QuerySession:
    """
    Tracks a single orchestration run from brief → analysis.
    Each run gets a unique UUID so results are traceable.
    """
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    brief: Optional[ResearchBrief] = None
    queries: List[SearchQuery] = field(default_factory=list)
    all_candidates: List[Paper] = field(default_factory=list)
    reranked_papers: List[Paper] = field(default_factory=list)
    selected_papers: List[Paper] = field(default_factory=list)
    paper_records: List["PaperRecord"] = field(default_factory=list)
    status: str = "created"            # created | searching | reranking | selecting | downloading | analysing | done | failed
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# PaperRecord — per-paper tracking through download + analysis
# ---------------------------------------------------------------------------

@dataclass
class PaperRecord:
    """
    Tracks a single paper through the download → analysis pipeline.
    Stored as metadata.json inside the downloads/<slug>/ folder.
    """
    # Identity
    title: str
    slug: str                            # lower-cased folder name
    arxiv_id: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    pdf_url: Optional[str] = None

    # Metadata
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: str = ""
    citation_count: int = 0
    abstract: str = ""

    # Scoring from reranker
    rerank_score: Optional[float] = None
    rerank_rationale: str = ""

    # Download state
    pdf_path: Optional[str] = None       # relative to paper folder
    pdf_downloaded: bool = False

    # Analysis state
    analysis_complete: bool = False
    analysis_path: Optional[str] = None  # relative to paper folder
    analysis_summary: Dict[str, Any] = field(default_factory=dict)

    # Session linkage
    session_ids: List[str] = field(default_factory=list)

    @staticmethod
    def slug_from_title(title: str) -> str:
        """Generate a filesystem-safe slug from a paper title."""
        import re
        slug = title.lower().strip()
        slug = re.sub(r"[^a-z0-9\s-]", "", slug)
        slug = re.sub(r"[\s]+", "_", slug)
        slug = re.sub(r"_+", "_", slug).strip("_")
        return slug[:120]  # cap length for filesystem safety

    @staticmethod
    def from_paper(paper: "Paper", session_id: str = "") -> "PaperRecord":
        """Create a PaperRecord from a search Paper."""
        record = PaperRecord(
            title=paper.title,
            slug=PaperRecord.slug_from_title(paper.title),
            arxiv_id=paper.arxiv_id,
            doi=paper.doi,
            url=paper.url,
            pdf_url=paper.pdf_url,
            authors=paper.authors,
            year=paper.year,
            venue=paper.venue,
            citation_count=paper.citation_count,
            abstract=paper.abstract,
            rerank_score=paper.rerank_score,
            rerank_rationale=paper.rerank_rationale,
        )
        if session_id:
            record.session_ids.append(session_id)
        return record
