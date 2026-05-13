"""
services/search/fusion/rerank.py — LLM-based paper rerank (gpt-5-nano).

After fusion returns the deduped candidate list, we ask gpt-5-nano to
rank them against the query. Cheap model = fast + ~free per call.

Returns a reordered copy of the candidate list. On error, returns the
input unchanged (never hide results behind an LLM failure).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Optional

from openai import AsyncOpenAI

from services.search.fusion.normalizer import UniformPaper

logger = logging.getLogger(__name__)

_RERANK_MODEL = os.environ.get("NW_RERANK_MODEL", "gpt-5-nano")
_MAX_TITLE_CHARS = 140
_MAX_ABSTRACT_CHARS = 350
_MAX_CANDIDATES = 40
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
        "You rank academic papers by relevance to a research query. "
        "Consider topical fit first, then recency + citations as tiebreakers. "
        "You must respond with JSON matching the schema described in the user message."
    )
    user = (
        f"Research domain pill: {pill}\n"
        f"Query: {query}\n\n"
        f"Candidates (indexed):\n{body}\n\n"
        f'Respond with a JSON object of the form: {{"order": [<index>, <index>, ...]}} '
        f"where the indices are candidates ranked best-first. Omit indices you "
        f'consider irrelevant. Example: {{"order": [3, 0, 7, 1]}}'
    )

    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        logger.info("[rerank] OPENAI_API_KEY not set; skipping rerank")
        return candidates

    # gpt-5-nano with reasoning_effort='minimal' is ~2s typical; rank is a
    # classification-ish task, not worth reasoning tokens.
    create_kwargs = {
        "model": _RERANK_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
    }
    if _RERANK_MODEL.startswith("gpt-5"):
        create_kwargs["reasoning_effort"] = "minimal"

    import time as _time
    _t0 = _time.monotonic()
    try:
        from core.portkey import portkey_openai_kwargs
        client = AsyncOpenAI(api_key=api_key, **portkey_openai_kwargs(api_key, is_async=True))
        resp = await asyncio.wait_for(
            client.chat.completions.create(**create_kwargs),
            timeout=_TIMEOUT_S,
        )
    except Exception as e:
        logger.warning("[rerank] LLM call failed: %s %r", type(e).__name__, e)
        return candidates

    # Per-session token logging (no-op outside pipeline_job entrypoint).
    try:
        from services.llm import record_llm_usage
        u = getattr(resp, "usage", None)
        if u is not None:
            record_llm_usage(
                provider="openai",
                model=_RERANK_MODEL,
                label="fusion.rerank",
                prompt_tokens=getattr(u, "prompt_tokens", None),
                completion_tokens=getattr(u, "completion_tokens", None),
                total_tokens=getattr(u, "total_tokens", None),
                elapsed_s=round(_time.monotonic() - _t0, 3),
                extra={"pill": pill, "candidate_count": len(ordered)},
            )
    except Exception:
        pass

    # The model may respond either as {"order": [..]} or as a bare array wrapped
    # by the json_object response format. Parse defensively.
    raw = resp.choices[0].message.content if resp.choices else ""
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

    # Validate + reorder. The prompt tells the LLM to omit irrelevant
    # indices, so we treat omissions as a real "below relevance bar" signal
    # — but only if the LLM gave us enough kept results to be meaningful.
    # Otherwise (lazy/buggy response) fall back to appending omitted ones in
    # fusion order, so we never blank out a search.
    seen: set[int] = set()
    kept: list[UniformPaper] = []
    for i in order_idx:
        if 0 <= i < len(ordered) and i not in seen:
            kept.append(ordered[i])
            seen.add(i)

    # Threshold: if the LLM kept at least min(3, half) results, trust the omit.
    min_kept_to_trust = min(3, max(1, len(ordered) // 2))
    trust_omit = len(kept) >= min_kept_to_trust

    if trust_omit:
        omitted = len(ordered) - len(kept)
        if omitted:
            logger.info("[rerank] dropping %d candidates flagged irrelevant by LLM", omitted)
        out = kept
    else:
        logger.info(
            "[rerank] LLM kept only %d/%d — appending omitted in fusion order",
            len(kept), len(ordered),
        )
        out = list(kept)
        for i, p in enumerate(ordered):
            if i not in seen:
                out.append(p)

    # Preserve any candidates we clipped off (beyond _MAX_CANDIDATES). These
    # never went to the LLM, so they're not "judged irrelevant" — keep them.
    out.extend(candidates[_MAX_CANDIDATES:])

    if top_k:
        # Guarantee top_k are in priority order, rest can be fusion order
        return out[:top_k] + candidates[top_k:][: max(0, len(candidates) - top_k)]
    return out
