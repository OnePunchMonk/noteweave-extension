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


# ---------------------------------------------------------------------------
# Progress.md generation prompt
# ---------------------------------------------------------------------------

_PROGRESS_SYSTEM_PROMPT = """\
You are a meticulous research engineer creating an experiment tracking template.
Your job is to create a structured progress.md that will serve as a LIVING DOCUMENT
for the continuation engine to read and update as experiments proceed.

This document MUST contain:
  1. Clear templates and placeholders for the continuation engine to fill in
  2. Instructions on WHAT to log, WHEN to log, and HOW to format entries
  3. Go/no-go criteria for each experimental phase
  4. A structured format the continuation engine can parse and append to

This document will be read by an AI continuation engine that:
  - Reads progress.md to understand current state
  - Decides what to do next
  - Appends results after each experiment
  - Makes go/no-go decisions based on the thresholds defined here

Be precise and machine-parseable. Use consistent table formats.
Do NOT fill in experimental results — only define the structure and instructions.
"""

_PROGRESS_USER_TEMPLATE = """\
Based on the experimental plan and analysis below, generate a progress.md
tracking template that the continuation engine will maintain.

## Research Brief
{brief_text}

## Experimental Plan Summary
{plan_summary}

## Papers Used (with trust scores)
{papers_summary}

## Requirements
Generate a progress.md with these EXACT sections:

### 1. Tracking Instructions
Write clear instructions for the continuation engine on:
- How to append results to the Results Log table below
- How to update phase statuses (NOT STARTED → IN PROGRESS → DONE / ABANDONED)
- When to make go/no-go decisions (after each phase completes)
- How to record observations (one bullet per insight, tagged with phase)
- When to escalate or abandon a phase (if metric threshold not met after N attempts)

### 2. Experiment Metadata
- Session ID placeholder
- Primary metric name, current baseline value, target value
- Failure condition from the brief
- Hardware constraints

### 3. Phase Tracker
For each phase in the experimental plan, create a row in a table:
| Phase | Description | Status | Go/No-Go Threshold | Max Attempts | Attempts | Result |
All statuses should be "NOT STARTED". Fill in thresholds from the plan.

### 4. Hyperparameter Registry
{hyperparam_section}
Format as a table per phase with columns: Parameter | Default | Range/Variations | Priority | Source Paper

### 5. Results Log (Template)
Empty table with EXACT columns the continuation engine should use:
| Timestamp | Phase | Experiment | Config | Metric | Value | Delta | Notes |
Add ONE row: the baseline entry with current metric value.
Include a comment: "<!-- CONTINUATION ENGINE: Append new rows here -->"

### 6. Decision Log (Template)
Empty table:
| Timestamp | Phase | Decision | Rationale | Next Action |
Include first entry: "Strategy selected" with brief rationale.
Include a comment: "<!-- CONTINUATION ENGINE: Append decisions here -->"

### 7. Continuation Engine Instructions
Write explicit instructions for the AI continuation engine:
- Read this file at the start of each continuation
- Check which phase is current (first "IN PROGRESS" or "NOT STARTED" phase)
- Run the next experiment for that phase
- Append results to the Results Log
- If go/no-go threshold met → mark phase DONE, advance to next
- If attempts exhausted without meeting threshold → mark ABANDONED, log decision
- Always update the Decision Log when changing phase status

Format as clean Markdown. Use tables where appropriate.
The key principle: this is a TEMPLATE, not a filled-in document.
"""

_HYPERPARAM_SECTION_ENABLED = """\
Based on the papers' reported hyperparameters and the experimental plan,
suggest specific VARIATIONS to try for each phase. For each hyperparameter:
- State the paper's default value
- Suggest 2-3 alternative values with rationale
- Note which variations are high-priority vs exploratory
Format as a table per phase."""

_HYPERPARAM_SECTION_DISABLED = """\
List the key hyperparameters from each phase with their paper-reported values.
No variations needed — just document the defaults."""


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
