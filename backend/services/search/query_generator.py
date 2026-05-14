"""
search/query_generator.py
=========================
Stage 2a — MECE query generation from a ResearchBrief.

The LLM produces 5 mutually exclusive, collectively exhaustive queries:
  1. Direct method-improvement query A
  2. Direct method-improvement query B (different angle)
  3. Metric-focused query
  4. Contrarian / failure-mode query
  5. Architecture / domain-alternative query

Each query is typed so downstream code can weight or filter by type.

Swap providers by changing config.yaml:query_generator.provider.
"""

from __future__ import annotations

import json
import re
from typing import List

from .config import QueryGeneratorConfig, SearchConfig
from .models import ResearchBrief, SearchQuery


from services.agents.prompts.search.query_generator import (
    SYSTEM_PROMPT as _SYSTEM_PROMPT,
    USER_TEMPLATE as _USER_TEMPLATE,
)



# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def generate_queries(
    brief: ResearchBrief,
    cfg: SearchConfig,
) -> List[SearchQuery]:
    """
    Generate MECE search queries from a research brief.

    Args:
        brief: Structured research brief.
        cfg:   SearchConfig (used to pick provider, model, key).

    Returns:
        List of 5 SearchQuery objects.

    Raises:
        ValueError: If LLM output cannot be parsed after retries.
    """
    qg = cfg.query_generator
    from services.llm.client import LLM
    from core.byok_context import pick_infra_model

    # Honor BYOK state — if user has only an Anthropic key, swap the
    # default OpenAI model for Claude so the call doesn't fail.
    chosen_model = pick_infra_model(qg.model)
    client = LLM(
        model=chosen_model,
        temperature=qg.temperature,
        max_tokens=qg.max_tokens,
    )

    user_prompt = _USER_TEMPLATE.format(brief_text=brief.to_text_block())

    last_error: Exception | None = None
    for attempt in range(3):
        try:
            raw = client.complete_sync(
                system=_SYSTEM_PROMPT,
                user=user_prompt,
                label="search.query_generator",
            )
            queries = _parse_response(raw)
            _validate_queries(queries)
            return queries
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            last_error = e
            # On retry, add explicit instruction to fix format
            user_prompt = (
                user_prompt
                + f"\n\nAttempt {attempt + 1} failed with: {e}. "
                "Return ONLY valid JSON with no markdown code fences."
            )

    raise ValueError(
        f"Query generation failed after 3 attempts. Last error: {last_error}"
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_response(raw: str) -> List[SearchQuery]:
    """Extract JSON from LLM response and parse into SearchQuery list."""
    # Strip markdown fences if present
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    # Find the JSON object
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        raise json.JSONDecodeError("No JSON object found", cleaned, 0)
    data = json.loads(match.group(0))

    # Surface first-principles reasoning in logs
    notes = data.get("first_principles_notes", "")
    if notes:
        import logging
        logging.getLogger(__name__).info(
            "[Query Gen] First-principles assessment: %s", notes
        )

    queries = []
    for item in data["queries"]:
        queries.append(SearchQuery(
            text=item["text"].strip(),
            query_type=item["type"].strip(),
            rationale=item.get("rationale", "").strip(),
        ))
    return queries


def _validate_queries(queries: List[SearchQuery]) -> None:
    """Basic sanity checks on parsed queries."""
    if len(queries) != 9:
        raise ValueError(f"Expected 9 queries, got {len(queries)}")
    expected_types = {
        "method_improvement_a",
        "method_improvement_b",
        "metric_focused",
        "contrarian",
        "alternative",
        "dataset_specific",
        "efficiency",
        "survey_or_benchmark",
        # 9th: anchored on the user's literal phrasing — guarantees that
        # a paper matching the user's actual words gets searched even
        # when the MECE expander drifts across runs.
        "user_phrasing",
    }
    actual_types = {q.query_type for q in queries}
    missing = expected_types - actual_types
    if missing:
        raise ValueError(f"Missing query types: {missing}")
    for q in queries:
        if not q.text:
            raise ValueError("Empty query text found")


def _pick_key(provider: str, cfg: SearchConfig) -> str:
    mapping = {
        "openai": cfg.openai_key,
        "anthropic": cfg.anthropic_key,
        "gemini": cfg.gemini_key,
    }
    return mapping.get(provider, "")
