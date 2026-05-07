"""
recommender/progress.py
========================
Generates and manages progress.md — the experiment progress tracker.

After each recommendation is generated, this module creates a structured
Markdown document that tracks:
  - What experiments have been run
  - Results and observations
  - Hyperparameter variations to try
  - What to do next

The progress.md is the primary input to the continuation engine.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


from services.agents.prompts.progress import (
    PROGRESS_SYSTEM_PROMPT as _PROGRESS_SYSTEM_PROMPT,
    PROGRESS_USER_TEMPLATE as _PROGRESS_USER_TEMPLATE,
    HYPERPARAM_SECTION_ENABLED as _HYPERPARAM_SECTION_ENABLED,
    HYPERPARAM_SECTION_DISABLED as _HYPERPARAM_SECTION_DISABLED,
)


class ProgressGenerator:
    """
    Generates progress.md documents from experimental plans.

    Uses the LLM to create structured experiment tracking documents
    that serve as input to the continuation engine.
    """

    def __init__(self, llm_provider=None):
        """
        Args:
            llm_provider: A core.LLMProvider instance. If None, progress.md
                         is generated from a template without LLM.
        """
        self._llm = llm_provider

    def generate(
        self,
        brief_text: str,
        plan_markdown: str,
        papers_summary: str,
        session_id: str,
        suggest_hyperparams: bool = True,
    ) -> str:
        """
        Generate a progress.md document.

        Args:
            brief_text: The research brief text.
            plan_markdown: The experimental plan markdown.
            papers_summary: Summary of papers with trust scores.
            session_id: UUID of this session.
            suggest_hyperparams: Whether to suggest hyperparameter variations.

        Returns:
            Markdown string for progress.md.
        """
        if self._llm:
            return self._generate_with_llm(
                brief_text, plan_markdown, papers_summary,
                session_id, suggest_hyperparams,
            )
        return self._generate_template(
            brief_text, papers_summary, session_id,
        )

    def _generate_with_llm(
        self,
        brief_text: str,
        plan_markdown: str,
        papers_summary: str,
        session_id: str,
        suggest_hyperparams: bool,
    ) -> str:
        """Generate progress.md using LLM."""
        # Truncate plan if needed (keep first 10k chars for context)
        plan_summary = plan_markdown[:10000]
        if len(plan_markdown) > 10000:
            plan_summary += "\n\n[... plan truncated for context ...]"

        hyperparam_section = (
            _HYPERPARAM_SECTION_ENABLED if suggest_hyperparams
            else _HYPERPARAM_SECTION_DISABLED
        )

        user_msg = _PROGRESS_USER_TEMPLATE.format(
            brief_text=brief_text,
            plan_summary=plan_summary,
            papers_summary=papers_summary,
            hyperparam_section=hyperparam_section,
        )

        try:
            content = self._llm.complete(_PROGRESS_SYSTEM_PROMPT, user_msg)
            if content:
                # Add metadata header
                header = self._build_header(session_id)
                return header + "\n\n" + content
        except Exception as e:
            logger.error("LLM progress generation failed: %s", e)

        # Fallback to template
        return self._generate_template(brief_text, papers_summary, session_id)

    def _generate_template(
        self,
        brief_text: str,
        papers_summary: str,
        session_id: str,
    ) -> str:
        """Generate a template progress.md without LLM — structured for continuation engine."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return f"""---
session_id: {session_id}
generated_at: {now}
type: progress_tracker
version: 2
---

# Experiment Progress Tracker

> Session `{session_id}` · Created {now}

## 1. Tracking Instructions

**For the Continuation Engine:**
- Read this file at the start of each continuation cycle
- Identify the current phase (first phase with status IN PROGRESS or NOT STARTED)
- Execute the next planned experiment for that phase
- Append results to the **Results Log** table (use exact column format)
- After each experiment, check the Go/No-Go threshold
- If threshold met → update phase status to DONE, move to next phase
- If max attempts exhausted → update status to ABANDONED, log in Decision Log
- Always add a row to the **Decision Log** when changing phase status

## 2. Experiment Metadata

{brief_text}

## 3. Phase Tracker

| # | Phase | Status | Go/No-Go Threshold | Max Attempts | Attempts | Result |
|---|-------|--------|-------------------|--------------|----------|--------|
| 1 | (see experimental plan) | NOT STARTED | (define threshold) | 3 | 0 | — |

> Update this table as phases progress.

## 4. Hyperparameter Registry

| Phase | Parameter | Default | Range / Variations | Priority | Source |
|-------|-----------|---------|-------------------|----------|--------|
| — | — | — | — | — | — |

> Fill from the experimental plan. The continuation engine should try variations in priority order.

## 5. Papers & Trust Scores

{papers_summary}

## 6. Results Log

| Timestamp | Phase | Experiment | Config | Metric | Value | Delta | Notes |
|-----------|-------|------------|--------|--------|-------|-------|-------|
| {now} | — | Baseline | current | — | (from brief) | — | Starting point |

<!-- CONTINUATION ENGINE: Append new rows here -->

## 7. Decision Log

| Timestamp | Phase | Decision | Rationale | Next Action |
|-----------|-------|----------|-----------|-------------|
| {now} | Setup | Papers selected, plan generated | Trust ranking + literature analysis | Begin Phase 1 |

<!-- CONTINUATION ENGINE: Append decisions here -->

## 8. Continuation Engine Instructions

1. Parse this file to find current phase (first NOT STARTED or IN PROGRESS)
2. Read the experimental plan for that phase's details
3. Execute the experiment with specified hyperparameters
4. Record results in Results Log with exact timestamp
5. Compare result against Go/No-Go threshold in Phase Tracker
6. Update Phase Tracker status accordingly
7. If phase complete or abandoned, add Decision Log entry
8. Save this file with updates
"""

    @staticmethod
    def _build_header(session_id: str) -> str:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return f"""---
session_id: {session_id}
generated_at: {now}
type: progress_tracker
---"""
