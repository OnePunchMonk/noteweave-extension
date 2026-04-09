"""
search/paper_selector.py
=========================
LLM-powered paper selection: given a list of reranked papers and the
original research brief, the model decides how many papers (1–7) are
*sufficient* to answer the research question.

This avoids:
  - Downloading too many papers (wasting time + tokens on deep analysis).
  - Downloading too few (missing critical context).

The LLM sees each paper's title + abstract + rerank rationale and returns
a JSON array of indices to keep, with a justification.

Swappable via config.yaml → paper_selector section.
"""

from __future__ import annotations

import json
import logging
import re
from typing import List

from .config import PaperSelectorConfig, SearchConfig
from .llm_client import LLMClient
from .models import Paper, ResearchBrief

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are a research librarian AI. Given a research brief (the root query) and \
a ranked list of candidate papers, your job is to select papers that together \
provide THOROUGH and COMBINABLE coverage to address the research question.

Selection criteria:
  - Each selected paper must be directly actionable for the research question.
  - Prefer BROADER coverage: include papers that cover different angles \
    (methods, architectures, datasets, failure modes, alternatives).
  - Actively look for COMBINABLE papers: papers that each solve a DIFFERENT \
    part of the same bottleneck. For example, if Paper A fixes output \
    representation and Paper B fixes rare-entity recall via a different \
    mechanism, BOTH should be selected — they can be combined.
  - Exclude only papers that are clearly redundant (same method, same results \
    as another selected paper, no complementary component) or entirely off-topic.
  - When in doubt between including or excluding a relevant paper, INCLUDE IT.
  - Select between {min_papers} and {max_papers} papers (inclusive). \
    Aim toward the higher end when papers address complementary sub-problems.

Return ONLY valid JSON (no markdown fences):
{{
  "selected_indices": [0, 1, 2, 5, 6],
  "count": 5,
  "justification": "Paper 0 covers X, paper 1 addresses Y from a different angle, paper 2 provides Z. Papers 0 and 1 are combinable: they fix different bottlenecks. Excluded papers 3 and 4 as redundant with paper 0."
}}
"""

_USER_TEMPLATE = """\
Research brief (root query):
{brief_text}

Ranked candidate papers ({n} papers):
{paper_block}

Select papers for thorough and combinable coverage (between {min_papers} and \
{max_papers}). Aim toward the higher end. Before deciding, consider: which \
papers address DIFFERENT sub-problems and could be combined to get the best \
of both? Include those pairs even if each individually seems partially \
redundant. Exclude only clear duplicates or entirely off-topic papers.
"""


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def select_papers(
    papers: List[Paper],
    brief: ResearchBrief,
    cfg: SearchConfig,
) -> List[Paper]:
    """
    Use an LLM to select the minimum sufficient set of papers.

    Args:
        papers: Reranked papers (best first).
        brief:  Original research brief.
        cfg:    SearchConfig with paper_selector section.

    Returns:
        Subset of papers deemed sufficient by the LLM (1–7 papers).
    """
    if not papers:
        return []

    ps = cfg.paper_selector

    # If we have fewer papers than min, return all
    if len(papers) <= ps.min_papers:
        logger.info("Only %d papers available (≤ min %d), keeping all.", len(papers), ps.min_papers)
        return papers

    client = LLMClient(
        provider=ps.provider,
        model=ps.model,
        api_key=_pick_key(ps.provider, cfg),
        temperature=ps.temperature,
        max_tokens=ps.max_tokens,
    )

    system = _SYSTEM_PROMPT.format(
        min_papers=ps.min_papers,
        max_papers=ps.max_papers,
    )
    user = _USER_TEMPLATE.format(
        brief_text=brief.to_text_block(),
        n=len(papers),
        paper_block=_build_paper_block(papers),
        min_papers=ps.min_papers,
        max_papers=ps.max_papers,
    )

    selected_indices: List[int] = []
    for attempt in range(3):
        try:
            raw = client.complete(system, user)
            selected_indices = _parse_selection(raw, len(papers), ps.min_papers, ps.max_papers)
            break
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning("Selection parse failed (attempt %d): %s", attempt + 1, e)
            user += (
                f"\n\nAttempt {attempt + 1} failed: {e}. "
                "Return ONLY valid JSON with selected_indices array."
            )

    if not selected_indices:
        # Fallback: take top min(max_papers, len(papers))
        n = min(ps.max_papers, len(papers))
        logger.warning("Paper selection failed, falling back to top %d papers.", n)
        return papers[:n]

    selected = [papers[i] for i in selected_indices]
    logger.info(
        "LLM selected %d papers: indices %s",
        len(selected), selected_indices,
    )
    return selected


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_paper_block(papers: List[Paper]) -> str:
    """Format papers for the selection prompt."""
    lines = []
    for i, p in enumerate(papers):
        meta_parts = []
        if p.year:
            meta_parts.append(f"Year: {p.year}")
        if p.citation_count:
            meta_parts.append(f"Citations: {p.citation_count}")
        if p.rerank_rationale:
            meta_parts.append(f"Relevance: {p.rerank_rationale[:200]}")
        meta = " | ".join(meta_parts) if meta_parts else "N/A"

        abstract_preview = (p.abstract[:400] + "…") if len(p.abstract) > 400 else p.abstract

        lines.append(
            f"[{i}] {p.title}\n"
            f"    {meta}\n"
            f"    {abstract_preview}\n"
        )
    return "\n".join(lines)


def _parse_selection(
    raw: str,
    total_papers: int,
    min_papers: int,
    max_papers: int,
) -> List[int]:
    """Parse LLM response into a list of valid paper indices."""
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        raise json.JSONDecodeError("No JSON found", cleaned, 0)

    data = json.loads(match.group(0))
    indices = data["selected_indices"]

    if not isinstance(indices, list):
        raise ValueError(f"selected_indices must be a list, got {type(indices)}")

    # Validate indices
    valid = [int(i) for i in indices if 0 <= int(i) < total_papers]
    # Remove duplicates preserving order
    seen: set[int] = set()
    unique: List[int] = []
    for i in valid:
        if i not in seen:
            seen.add(i)
            unique.append(i)

    # Enforce bounds
    if len(unique) < min_papers:
        raise ValueError(f"Only {len(unique)} valid indices, need ≥ {min_papers}")
    if len(unique) > max_papers:
        unique = unique[:max_papers]

    return unique


def _pick_key(provider: str, cfg: SearchConfig) -> str:
    return {
        "openai": cfg.openai_key,
        "anthropic": cfg.anthropic_key,
        "gemini": cfg.gemini_key,
    }.get(provider, "")
