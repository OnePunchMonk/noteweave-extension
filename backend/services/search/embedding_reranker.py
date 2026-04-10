"""
search/embedding_reranker.py
============================
Embedding-based paper reranking using local SentenceTransformer model.

Loads the model once (lazy singleton) and computes embeddings in-process
instead of calling the external platforms.noteweave.io API.
"""

from __future__ import annotations

import logging
from typing import List

import numpy as np

from .models import Paper, ResearchBrief

logger = logging.getLogger(__name__)

# ── Lazy model singleton ─────────────────────────────────────────────────────

_model = None
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


def _get_model():
    """Load SentenceTransformer once, reuse across calls."""
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        logger.info("Loading embedding model: %s ...", MODEL_NAME)
        _model = SentenceTransformer(MODEL_NAME)
        logger.info("Model loaded — dim = %d", _model.get_sentence_embedding_dimension())
    return _model


def _get_embeddings(texts: List[str]) -> np.ndarray:
    """Compute embeddings locally using SentenceTransformer."""
    logger.info("Computing embeddings for %d texts (local) ...", len(texts))

    model = _get_model()
    embeddings: np.ndarray = model.encode(
        texts,
        batch_size=64,
        show_progress_bar=False,
        normalize_embeddings=True,  # L2-normalized for cosine sim via dot product
    )

    return embeddings.astype(np.float32)


def rerank_by_embedding(
    papers: List[Paper],
    brief: ResearchBrief,
    model_name: str = "all-MiniLM-L6-v2",
    top_n: int = 15,
) -> List[Paper]:
    """
    Rerank papers by cosine similarity between query embedding and paper embedding.

    Args:
        papers:     Candidate papers (should have abstract).
        brief:      Research brief (used as the query).
        model_name: Ignored (uses local MODEL_NAME).
        top_n:      Number of top papers to return.

    Returns:
        Papers sorted by cosine similarity (highest first), truncated to top_n.
    """
    if not papers:
        return []

    # Build query text from brief
    query_text = brief.to_text_block()

    # Build paper texts
    paper_texts = []
    for p in papers:
        text = p.title
        if p.abstract:
            text += ". " + p.abstract
        paper_texts.append(text)

    # Encode query + all papers in one batch
    all_texts = [query_text] + paper_texts
    embeddings = _get_embeddings(all_texts)

    query_emb = embeddings[0]
    paper_embs = embeddings[1:]

    # Cosine similarity (embeddings are already L2-normalized)
    similarities = np.dot(paper_embs, query_emb)

    # Write scores back onto papers
    for paper, sim in zip(papers, similarities):
        paper.rerank_score = float(sim)
        paper.rerank_rationale = f"cosine_similarity={sim:.4f}"

    sorted_papers = sorted(papers, key=lambda p: p.rerank_score or 0.0, reverse=True)
    return sorted_papers[:top_n]
