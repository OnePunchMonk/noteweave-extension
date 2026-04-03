"""
search/__init__.py
==================
Public API for the search pipeline.

Quick usage:
    from search import run_search, ResearchBrief

    brief = ResearchBrief(
        system_description="BM25 retrieval for product search",
        primary_metric="F1",
        current_value=0.71,
        target_value=0.80,
        dataset="BEIR/NQ",
        tried_so_far="Tried reranker, got 0.73",
        prior_results="F1=0.73",
        hardware="1x A100",
        timeline_days=14,
        failure_condition="No improvement in 2 weeks",
    )
    result = run_search(brief)
    for paper in result.ranked_papers:
        print(paper.title, paper.rerank_score)
"""

from .models import (
    ResearchBrief,
    SearchQuery,
    Paper,
    SearchResult,
    QuerySession,
    PaperRecord,
)
from .config import load_config, SearchConfig
from .pipeline import run as run_search
from .benchmark import run_benchmark, BenchmarkReport, BUILTIN_GOLD
from .orchestrator import Orchestrator
from .tiered_reranker import tiered_rerank
from .paper_selector import select_papers
from .download_manager import DownloadManager
from .analysis_runner import AnalysisRunner
from .recommender import Recommender

__all__ = [
    "ResearchBrief",
    "SearchQuery",
    "Paper",
    "SearchResult",
    "QuerySession",
    "PaperRecord",
    "SearchConfig",
    "load_config",
    "run_search",
    "run_benchmark",
    "BenchmarkReport",
    "BUILTIN_GOLD",
    "Orchestrator",
    "tiered_rerank",
    "select_papers",
    "DownloadManager",
    "AnalysisRunner",
    "Recommender",
]
