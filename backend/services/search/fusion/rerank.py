"""
services/search/fusion/rerank.py — LLM-based paper rerank.

After fusion returns the deduped candidate list, we ask a small cheap model
to rank them against the query. Default is gpt-5-nano (override via env
NW_RERANK_MODEL — e.g. "claude-haiku-4-5" works too).

Returns a reordered copy of the candidate list. On error, returns the
input unchanged (never hide results behind an LLM failure).
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

from services.search.fusion.normalizer import UniformPaper

logger = logging.getLogger(__name__)

_RERANK_MODEL = os.environ.get("NW_RERANK_MODEL", "gpt-5-nano")
_MAX_TITLE_CHARS = 140
_MAX_ABSTRACT_CHARS = 350
_MAX_CANDIDATES = 100  # bumped from 40: search_papers_v2 now sends 1 deep query (limit=100); rerank should see all of them
_TIMEOUT_S = 45.0


def _paper_line(i: int, p: UniformPaper) -> str:
    title = (p.get("title") or "")[:_MAX_TITLE_CHARS]
    abstract = (p.get("abstract") or "").replace("\n", " ")[:_MAX_ABSTRACT_CHARS]
    year = p.get("publication_year") or "?"
    src = p.get("source") or "?"
    cites = p.get("citation_count") or 0
    return f"[{i}] ({src}, {year}, {cites} cites) {title}\n    {abstract}"


async def rerank_papers(
    query: str,
    candidates: list[UniformPaper],
    *,
    top_k: Optional[int] = None,
    pill: str = "general",
) -> list[UniformPaper]:
    """Return `candidates` reordered by LLM-judged relevance.

    Args:
        query: the user's research intent (raw text).
        candidates: fusion search result (already deduped).
        top_k: if set, only the top_k are guaranteed in priority order;
               the rest keep their fusion order appended after.
        pill: the pill key, passed as a hint to the model.

    Behavior:
      - If fewer than 3 candidates, returns them as-is (not worth a call).
      - If LLM fails/times out, returns input unchanged.
      - Truncates candidates to _MAX_CANDIDATES before sending.
    """
    if not query.strip() or len(candidates) < 3:
        return candidates

    # Trim to cap input tokens
    ordered = candidates[:_MAX_CANDIDATES]

    body = "\n\n".join(_paper_line(i, p) for i, p in enumerate(ordered))
    system = (
        "Rank papers by relevance to the user's query.\n"
        "Prefer papers whose title or abstract DIRECTLY answers the query "
        "over papers that are merely in the same area. Older direct hits "
        "beat newer adjacent work — recency only matters as a tiebreaker "
        "between papers of comparable topical fit.\n"
        'Respond with JSON: {"order": [<index>, ...]} best-first. '
        "Include ALL indices — do not omit any. Place lower-confidence "
        "papers later rather than dropping them."
    )
    user = (
        f"Query: {query}\n\n"
        f"Candidates (indexed):\n{body}"
    )

    # Reasoning effort is OpenAI-only (gpt-5 family). On Claude the helper
    # ignores it. Skipping reasoning saves tokens — rerank is classification-ish.
    from services.llm.client import LLM
    from utils.llm_utils import BYOKInvalidKeyError, BYOKMissingKeyError
    from core.byok_context import pick_infra_model
    model = pick_infra_model(_RERANK_MODEL)
    try:
        raw = await LLM(model, timeout=_TIMEOUT_S).complete(
            system=system,
            user=user,
            json_mode=True,
            reasoning_effort="minimal",
            label="fusion.rerank",
            extra_metadata={"pill": pill, "candidate_count": str(len(ordered))},
        )
    except (BYOKInvalidKeyError, BYOKMissingKeyError):
        # Surface BYOK errors to the user via the pipeline error path.
        raise
    except Exception as e:
        logger.warning("[rerank] LLM call failed: %s %r", type(e).__name__, e)
        return candidates

    # The model may respond either as {"order": [..]} or as a bare array.
    # Parse defensively — Claude has no native JSON-mode so trailing prose
    # is possible despite the prompt instruction.
    order_idx: list[int] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            order_idx = [int(x) for x in parsed if isinstance(x, (int, float))]
        elif isinstance(parsed, dict):
            for key in ("order", "indices", "ranking"):
                if isinstance(parsed.get(key), list):
                    order_idx = [int(x) for x in parsed[key] if isinstance(x, (int, float))]
                    break
    except (json.JSONDecodeError, TypeError, ValueError) as e:
        logger.warning("[rerank] could not parse LLM output: %s | raw=%r", e, raw[:200])
        return candidates

    if not order_idx:
        logger.info("[rerank] LLM returned empty order; keeping fusion order")
        return candidates

    # Validate + reorder. The prompt now tells the LLM to include ALL
    # indices, so partial responses are treated as "model was lazy" not
    # "model thinks the rest are irrelevant" — we always preserve omitted
    # papers in their fusion-rank order at the tail. A single weak rerank
    # prompt should never silently drop matches the user came to find.
    seen: set[int] = set()
    kept: list[UniformPaper] = []
    for i in order_idx:
        if 0 <= i < len(ordered) and i not in seen:
            kept.append(ordered[i])
            seen.add(i)

    out = list(kept)
    omitted_count = 0
    for i, p in enumerate(ordered):
        if i not in seen:
            out.append(p)
            omitted_count += 1
    if omitted_count:
        logger.info(
            "[rerank] LLM ranked %d/%d; appending %d omitted in fusion order",
            len(kept), len(ordered), omitted_count,
        )

    # Preserve any candidates we clipped off (beyond _MAX_CANDIDATES). These
    # never went to the LLM, so they're not "judged irrelevant" — keep them.
    out.extend(candidates[_MAX_CANDIDATES:])

    if top_k:
        # Guarantee top_k are in priority order, rest can be fusion order
        return out[:top_k] + candidates[top_k:][: max(0, len(candidates) - top_k)]
    return out
