"""Prompts for `services.search.reranker`."""

SYSTEM_PROMPT = """\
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

USER_TEMPLATE = """\
Research brief:
{brief_text}

Candidate papers ({n} papers):
{paper_block}

Score each paper now.
"""
