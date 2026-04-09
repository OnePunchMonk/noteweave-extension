"""
search/tiered_reranker.py
=========================
Tiered reranking pipeline (currently single-stage by default):

    Stage 1: SPECTER2 embedding cosine similarity (scientific paper embeddings)
    Stage 2: OpenAI LLM scoring  [disabled — benchmark shows Stage 1 alone is better]

Both stages compare candidates against the **root query** (brief.to_text_block()),
NOT against the generated search queries.  This prevents query-drift from
contaminating relevance judgements.

Benchmark results (gpt-5.4-mini judge, 10 papers vs full research brief):
  - SPECTER2 only (stage2_enabled=false):  8.10 mean score, 7s latency  ← current
  - SPECTER2 + LLM Stage 2:               7.47 mean score, 36s latency
  - MiniLM + LLM Stage 2:                 7.05 mean score, 34s latency

    ┌─────────────┐      ┌─────────────────┐
    │ ~200 papers  │─────▶│ SPECTER2 top-10  │
    │ (filtered)   │      │ (title+abstract) │
    └─────────────┘      └─────────────────┘

Design:
- Protocol-based: any reranker implementing RerankerStage can be plugged in.
- DRY: both stages share the same Paper model and scoring fields.
- Config-driven: stage1_model, stage1_top_n, stage2_enabled from config.yaml.
"""

from __future__ import annotations

import logging
from typing import List, Protocol

from .config import SearchConfig
from .embedding_reranker import rerank_by_embedding
from .models import Paper, ResearchBrief
from .reranker import rerank as llm_rerank

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Protocol — any reranker stage must implement this
# ---------------------------------------------------------------------------

class RerankerStage(Protocol):
    """Interface for a reranking stage."""

    def rerank(
        self,
        papers: List[Paper],
        brief: ResearchBrief,
        top_n: int,
    ) -> List[Paper]: ...


# ---------------------------------------------------------------------------
# Stage 1: Embedding-based (fast, free)
# ---------------------------------------------------------------------------

class EmbeddingRerankerStage:
    """Wraps embedding_reranker.rerank_by_embedding as a RerankerStage."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self.model_name = model_name

    def rerank(
        self,
        papers: List[Paper],
        brief: ResearchBrief,
        top_n: int,
    ) -> List[Paper]:
        logger.info(
            "[Stage 1] Embedding rerank: %d papers → top %d (model=%s)",
            len(papers), top_n, self.model_name,
        )
        return rerank_by_embedding(
            papers=papers,
            brief=brief,
            model_name=self.model_name,  # type: ignore[arg-type]
            top_n=top_n,
        )


# ---------------------------------------------------------------------------
# Stage 2: LLM-based (precise, costs tokens)
# ---------------------------------------------------------------------------

class LLMRerankerStage:
    """Wraps reranker.rerank as a RerankerStage."""

    def __init__(self, cfg: SearchConfig):
        self.cfg = cfg

    def rerank(
        self,
        papers: List[Paper],
        brief: ResearchBrief,
        top_n: int,
    ) -> List[Paper]:
        logger.info(
            "[Stage 2] LLM rerank: %d papers → top %d (model=%s)",
            len(papers), top_n, self.cfg.reranker.model,
        )
        return llm_rerank(
            papers=papers,
            brief=brief,
            cfg=self.cfg,
            top_n=top_n,
        )


# ---------------------------------------------------------------------------
# Public entry point — tiered rerank
# ---------------------------------------------------------------------------

def tiered_rerank(
    papers: List[Paper],
    brief: ResearchBrief,
    cfg: SearchConfig,
    final_top_n: int | None = None,
) -> List[Paper]:
    """
    Two-stage reranking:
      1. Embedding model (fast) narrows pool to stage1_top_n.
      2. LLM model (precise) picks the final top_n.

    Both stages compare against the ROOT QUERY (brief.to_text_block()),
    not the generated search queries.

    Args:
        papers:      Filtered candidate papers.
        brief:       Original research brief (the root query).
        cfg:         SearchConfig with tiered_reranker section.
        final_top_n: Override for final output size.
                     Defaults to cfg.retrieval.top_n_after_rerank.

    Returns:
        Sorted list of papers (highest relevance first).
    """
    if not papers:
        return []

    tr = cfg.tiered_reranker
    top_n = final_top_n or cfg.retrieval.top_n_after_rerank

    # ── Stage 1: Embedding (skip if torch/sentence-transformers unavailable) ──
    try:
        stage1 = EmbeddingRerankerStage(model_name=tr.stage1_model)
        stage1_results = stage1.rerank(
            papers=papers,
            brief=brief,
            top_n=tr.stage1_top_n,
        )
        logger.info("[Stage 1] %d → %d candidates", len(papers), len(stage1_results))
    except (ImportError, ModuleNotFoundError) as e:
        logger.warning("[Stage 1] Embedding reranker unavailable (%s), using all papers for LLM reranking", e)
        stage1_results = papers[:tr.stage1_top_n]  # Take first N as fallback

    # ── Stage 2: LLM (optional) ──
    if tr.stage2_enabled and stage1_results:
        # Clear embedding scores so LLM scores are clean
        for p in stage1_results:
            p.rerank_score = None
            p.rerank_rationale = ""

        stage2 = LLMRerankerStage(cfg=cfg)
        final_results = stage2.rerank(
            papers=stage1_results,
            brief=brief,
            top_n=top_n,
        )
        logger.info("[Stage 2] %d → %d candidates", len(stage1_results), len(final_results))
        return final_results

    # Stage 2 disabled — return stage 1 results truncated
    logger.info("[Stage 2] Disabled, returning stage-1 top %d", top_n)
    return stage1_results[:top_n]
