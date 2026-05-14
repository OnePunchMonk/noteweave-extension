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
from .models import Paper, ResearchBrief

logger = logging.getLogger(__name__)


from services.agents.prompts.search.paper_selector import (
    SYSTEM_PROMPT as _SYSTEM_PROMPT,
    USER_TEMPLATE as _USER_TEMPLATE,
)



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

    from services.llm.client import LLM
    client = LLM(
        model=ps.model,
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
            raw = client.complete_sync(
                system=system, user=user, label="search.paper_selector",
            )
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
