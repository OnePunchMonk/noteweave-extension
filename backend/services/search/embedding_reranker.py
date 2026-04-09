"""
search/embedding_reranker.py
============================
Embedding-based paper reranking via external API.

Sends texts to an embedding API endpoint, gets back vectors,
computes cosine similarity to rerank papers by relevance.

API contract:
  POST {EMBEDDING_API_URL}
  Body: {"texts": ["query text", "paper 1 title. abstract", ...]}
  Response: {"embeddings": [[0.1, 0.2, ...], [0.3, 0.4, ...], ...]}

Each embedding is a float vector (dimension depends on the model).
"""

from __future__ import annotations

import logging
import os
from typing import List

import numpy as np
import requests

from .models import Paper, ResearchBrief

logger = logging.getLogger(__name__)

EMBEDDING_API_URL = os.environ.get("EMBEDDING_API_URL", "https://platforms.noteweave.io/embed")
EMBEDDING_API_KEY = os.environ.get("EMBEDDING_API_KEY", "")


def _get_embeddings(texts: List[str]) -> np.ndarray:
    """Call the NoteWeave embedding API and return normalized vectors."""
    logger.info("Calling embedding API for %d texts...", len(texts))

    resp = requests.post(
        EMBEDDING_API_URL,
        json={"key": EMBEDDING_API_KEY, "texts": texts},
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()

    embeddings = np.array(data["embeddings"], dtype=np.float32)

    # L2-normalize for cosine similarity via dot product
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms[norms == 0] = 1  # avoid division by zero
    embeddings = embeddings / norms

    return embeddings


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
        model_name: Passed to API for model selection (ignored if API uses fixed model).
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
