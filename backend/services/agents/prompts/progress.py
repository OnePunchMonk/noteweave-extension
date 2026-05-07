"""Prompts for progress.md generation (recommender continuation tracker).

Originally defined inline in `services/recommender/progress.py`.
"""

PROGRESS_SYSTEM_PROMPT = """\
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

PROGRESS_USER_TEMPLATE = """\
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

HYPERPARAM_SECTION_ENABLED = """\
Based on the papers' reported hyperparameters and the experimental plan,
suggest specific VARIATIONS to try for each phase. For each hyperparameter:
- State the paper's default value
- Suggest 2-3 alternative values with rationale
- Note which variations are high-priority vs exploratory
Format as a table per phase."""

HYPERPARAM_SECTION_DISABLED = """\
List the key hyperparameters from each phase with their paper-reported values.
No variations needed — just document the defaults."""
