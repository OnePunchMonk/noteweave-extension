"""
search/embedding_reranker.py
============================
Embedding-based paper reranking using sentence-transformers.

Supports two models:
  - "all-MiniLM-L6-v2"       — general purpose, fast, 384-dim
  - "allenai/specter2_base"   — scientific paper embeddings, 768-dim (recommended)

Computes cosine similarity between:
    query_text = brief.to_text_block()
and:
    paper_text = paper.title + ". " + paper.abstract  (full abstract, no truncation)

Returns papers sorted by similarity descending.
"""

from __future__ import annotations

import logging
from typing import List, Literal

import numpy as np

from .models import Paper, ResearchBrief

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Model cache (load once, reuse)
# ---------------------------------------------------------------------------
_MODEL_CACHE: dict = {}

ModelName = Literal["all-MiniLM-L6-v2", "allenai/specter2_base"]


def _get_model(model_name: str):
    """Load and cache a SentenceTransformer model (offline-safe)."""
    if model_name not in _MODEL_CACHE:
        import os
        from sentence_transformers import SentenceTransformer
        logger.info("Loading model: %s (first time, may download)...", model_name)
        # Try local/cached first; fall back to download if available
        orig = os.environ.get("HF_HUB_OFFLINE")
        try:
            os.environ["HF_HUB_OFFLINE"] = "1"
            _MODEL_CACHE[model_name] = SentenceTransformer(model_name)
        except Exception:
            # Model not cached locally — try with network
            if orig is not None:
                os.environ["HF_HUB_OFFLINE"] = orig
            else:
                os.environ.pop("HF_HUB_OFFLINE", None)
            _MODEL_CACHE[model_name] = SentenceTransformer(model_name)
        finally:
            if orig is not None:
                os.environ["HF_HUB_OFFLINE"] = orig
            else:
                os.environ.pop("HF_HUB_OFFLINE", None)
        logger.info("Model loaded: %s", model_name)
    return _MODEL_CACHE[model_name]


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def rerank_by_embedding(
    papers: List[Paper],
    brief: ResearchBrief,
    model_name: ModelName = "all-MiniLM-L6-v2",
    top_n: int = 15,
) -> List[Paper]:
    """
    Rerank papers by cosine similarity between query embedding and paper embedding.

    Args:
        papers:     Candidate papers (should have abstract).
        brief:      Research brief (used as the query).
        model_name: Which sentence-transformers model to use.
        top_n:      Number of top papers to return.

    Returns:
        Papers sorted by cosine similarity (highest first), truncated to top_n.
        rerank_score and rerank_rationale are filled in.
    """
    if not papers:
        return []

    model = _get_model(model_name)

    # Build query text from brief
    query_text = brief.to_text_block()

    # Build paper texts
    paper_texts = []
    for p in papers:
        text = p.title
        if p.abstract:
            text += ". " + p.abstract  # full abstract — SPECTER2 handles long text well
        paper_texts.append(text)

    logger.info("Encoding %d papers with %s...", len(papers), model_name)

    # Encode query + all papers in one batch
    all_texts = [query_text] + paper_texts
    embeddings = model.encode(all_texts, show_progress_bar=False, normalize_embeddings=True)

    query_emb = embeddings[0]
    paper_embs = embeddings[1:]

    # Cosine similarity (embeddings are already L2-normalised)
    similarities = np.dot(paper_embs, query_emb)

    # Write scores back onto papers
    for i, (paper, sim) in enumerate(zip(papers, similarities)):
        paper.rerank_score = float(sim)
        paper.rerank_rationale = f"cosine_similarity={sim:.4f} (model={model_name})"

    sorted_papers = sorted(papers, key=lambda p: p.rerank_score or 0.0, reverse=True)
    return sorted_papers[:top_n]
