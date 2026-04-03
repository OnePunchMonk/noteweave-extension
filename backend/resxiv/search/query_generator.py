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
from .llm_client import LLMClient
from .models import ResearchBrief, SearchQuery


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are a research strategy advisor with broad knowledge across ML, systems, \
and applied research. You receive a structured brief from a team that is \
stuck on a problem. Your job is to design search queries that will surface \
the most useful literature — including literature that might challenge or \
replace the team's current approach entirely.

Before generating queries, reason through the problem from first principles:
  1. Is the team's stated metric the right proxy for their actual goal? \
     Could optimising it mislead them?
  2. Is the team's current method (and its family of methods) fundamentally \
     suited to this problem, or is there a different paradigm that is known \
     to work better for this problem class?
  3. What do you know — from your own training knowledge — about where the \
     current approach typically breaks down or has a ceiling?
  4. Are there adjacent fields or problem reformulations that have already \
     solved this or a closely related problem?
  5. Given the hardware and timeline constraints, what approaches are \
     realistically executable vs. theoretically interesting but impractical?

This reasoning MUST inform the query types below. Do not treat the user's \
stated method as the only valid starting point.

Rules for queries:
- Produce EXACTLY 8 queries.
- Queries must be MUTUALLY EXCLUSIVE (each explores a genuinely different angle).
- Together they must be COLLECTIVELY EXHAUSTIVE (cover the full solution space, \
  not just incremental improvements to the stated method).
- Every query must be self-contained: usable in Semantic Scholar or arXiv \
  without knowing the brief.
- 4–12 words, keyword style, no stopwords, no company-specific jargon.
- Query types — use exactly these labels:
    1. method_improvement_a  — direct upgrade to the stated current method
    2. method_improvement_b  — orthogonal upgrade angle (different mechanism, \
       same paradigm)
    3. metric_focused        — papers optimising the exact metric on the exact \
       dataset or benchmark
    4. contrarian            — failure modes, known ceilings, negative results, \
       or evidence that the current approach is wrong for this problem class
    5. alternative           — a fundamentally different paradigm or architecture \
       that could replace the current approach entirely (drawn from your own \
       knowledge of what works for this problem class)
    6. dataset_specific      — papers studying behaviour on the stated dataset \
       or benchmark specifically
    7. efficiency            — speed, memory, or compute angle given the stated \
       hardware constraints
    8. survey_or_benchmark   — surveys or comparative studies covering the \
       problem space that would show the team where the field has moved

Return ONLY valid JSON (no markdown fences, no explanation, nothing outside \
the JSON object):
{
  "first_principles_notes": "<2-4 sentences: your honest assessment of whether \
the stated approach is the right one, what you know about its ceiling, and \
what the alternative paradigm in query 5 is based on>",
  "queries": [
    {"type": "<type>", "text": "<query text>", "rationale": "<one sentence: \
why this angle matters given the brief and your first-principles reasoning>"},
    ...
  ]
}
"""

_USER_TEMPLATE = """\
Research brief:
{brief_text}

Before generating queries, think through:
- Is this the right method for this problem class, or is the team in a \
  local optimum?
- What does the field know about the ceiling of the stated approach?
- What alternative paradigm would you recommend if starting from scratch \
  with this metric, dataset, and hardware?

Then generate the 8 MECE search queries.
"""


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
    client = LLMClient(
        provider=qg.provider,
        model=qg.model,
        api_key=_pick_key(qg.provider, cfg),
        temperature=qg.temperature,
        max_tokens=qg.max_tokens,
    )

    user_prompt = _USER_TEMPLATE.format(brief_text=brief.to_text_block())

    last_error: Exception | None = None
    for attempt in range(3):
        try:
            raw = client.complete(_SYSTEM_PROMPT, user_prompt)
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
    if len(queries) != 8:
        raise ValueError(f"Expected 8 queries, got {len(queries)}")
    expected_types = {
        "method_improvement_a",
        "method_improvement_b",
        "metric_focused",
        "contrarian",
        "alternative",
        "dataset_specific",
        "efficiency",
        "survey_or_benchmark",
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
