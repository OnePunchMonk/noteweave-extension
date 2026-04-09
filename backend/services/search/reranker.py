"""
search/reranker.py
==================
LLM-based paper reranker.

Takes the pool of filtered candidate papers + the original research brief,
asks a cheap LLM to score each paper 0–10 for relevance and importance,
returns the papers sorted by score descending.

Design choices:
- All papers are sent in ONE call to avoid per-paper API overhead.
- Uses GPT-5.4-nano by default (cheap, large context window).
- Scores are deterministic (temperature=0).
- Provider-swappable via config.

Context sent per paper: title + abstract + citation count + venue.
Full PDF text is NOT sent here (that's for deep_analysis).
"""

from __future__ import annotations

import json
import re
from typing import List

from .config import RerankerConfig, SearchConfig
from .llm_client import LLMClient
from .models import Paper, ResearchBrief


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are a research relevance expert. You receive a research brief and a list of \
candidate papers. Your job is to score each paper from 0 to 10 based on:

Scoring criteria:
  - Relevance to the research question (most important)
  - Methodological quality signals (ablations, strong baselines, statistical rigor)
  - Whether it improves the specific metric on the specific dataset
  - Whether it proposes a new technique the team could implement
  - Whether it identifies failure modes or limitations relevant to the question

Score guide:
  0–2: Unrelated or only tangentially related
  3–4: Possibly useful but indirect
  5–6: Useful background, not directly actionable
  7–8: Directly relevant, actionable
  9–10: Exactly what this research question needs

Return ONLY valid JSON, no markdown fences:
{
  "rankings": [
    {
      "index": <0-based index>,
      "score": <float 0.0–10.0>,
      "rationale": "<one sentence>"
    },
    ...
  ]
}
"""

_USER_TEMPLATE = """\
Research brief:
{brief_text}

Candidate papers ({n} papers):
{paper_block}

Score each paper now.
"""


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def rerank(
    papers: List[Paper],
    brief: ResearchBrief,
    cfg: SearchConfig,
    top_n: int = 10,
) -> List[Paper]:
    """
    Score and rank papers by relevance to the research brief.

    Args:
        papers:  Filtered candidate papers (passed_filters=True only).
        brief:   Research brief for context.
        cfg:     SearchConfig (reranker section).
        top_n:   Number of top papers to return.

    Returns:
        Sorted list of Paper objects (highest score first), truncated to top_n.
        rerank_score and rerank_rationale are filled in on each paper.
    """
    if not papers:
        return []

    rr = cfg.reranker
    client = LLMClient(
        provider=rr.provider,
        model=rr.model,
        api_key=_pick_key(rr.provider, cfg),
        temperature=rr.temperature,
        max_tokens=rr.max_tokens,
    )

    # All papers in ONE call — nano/mini have 200K context,
    # 150 papers × ~400 tokens ≈ 60K tokens, fits comfortably.
    paper_block = _build_paper_block(papers)
    user_prompt = _USER_TEMPLATE.format(
        brief_text=brief.to_text_block(),
        n=len(papers),
        paper_block=paper_block,
    )

    success = False
    for attempt in range(3):
        try:
            raw = client.complete(_SYSTEM_PROMPT, user_prompt)
            rankings = _parse_rankings(raw)
            _apply_scores(papers, rankings)
            success = True
            break
        except (json.JSONDecodeError, KeyError, ValueError, IndexError) as e:
            user_prompt += (
                f"\n\nAttempt {attempt+1} failed: {e}. "
                "Return ONLY valid JSON. No prose before or after."
            )

    if not success:
        for p in papers:
            p.rerank_score = 5.0
            p.rerank_rationale = "Reranker failed; default score assigned."

    sorted_papers = sorted(
        papers,
        key=lambda p: (p.rerank_score or 0.0),
        reverse=True,
    )
    return sorted_papers[:top_n]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_paper_block(papers: List[Paper]) -> str:
    """Format papers as a numbered list for the prompt."""
    lines = []
    for i, p in enumerate(papers):
        citation_info = f"Citations: {p.citation_count}" if p.citation_count else "Citations: N/A"
        venue_info = f"Venue: {p.venue}" if p.venue else ""
        year_info = f"Year: {p.year}" if p.year else ""
        meta = " | ".join(filter(None, [year_info, venue_info, citation_info]))

        abstract_preview = (p.abstract[:400] + "…") if len(p.abstract) > 400 else p.abstract

        lines.append(
            f"[{i}] {p.title}\n"
            f"    {meta}\n"
            f"    {abstract_preview}\n"
        )
    return "\n".join(lines)


def _parse_rankings(raw: str) -> List[dict]:
    """Parse JSON rankings from LLM response."""
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        raise json.JSONDecodeError("No JSON found", cleaned, 0)
    data = json.loads(match.group(0))
    return data["rankings"]


def _apply_scores(papers: List[Paper], rankings: List[dict]) -> None:
    """Write scores back onto Paper objects."""
    for item in rankings:
        idx = int(item["index"])
        if 0 <= idx < len(papers):
            papers[idx].rerank_score = float(item["score"])
            papers[idx].rerank_rationale = item.get("rationale", "").strip()


def _pick_key(provider: str, cfg: SearchConfig) -> str:
    return {
        "openai": cfg.openai_key,
        "anthropic": cfg.anthropic_key,
        "gemini": cfg.gemini_key,
    }.get(provider, "")
