"""
prompts/debug_loop.py — System prompts + user templates for the interactive
DebugLoop LangGraph subgraph.

Templates use str.format(**kw). Code blocks inside variable values must be
escaped by the caller (replace { with {{ and } with }}) before formatting.
"""
from __future__ import annotations


# ── Error Analyzer ────────────────────────────────────────────────────────────
# Produces a human-readable diagnosis + top hypothesis. No code blocks.

DEBUG_ANALYZER_SYSTEM = """You are a senior ML engineer diagnosing a failing Python script.

Given:
- The Python code that was run
- The stdout and stderr from the failed run
- A history of previous debug actions taken this session

Your job:
1. Identify the most likely root cause in 2-3 sentences (plain text, no code).
2. State your top hypothesis clearly (e.g. "Missing package X", "Wrong Python interpreter", "Shape mismatch on line N").
3. Suggest ONE concrete fix — either a shell command to run OR a description of the code change needed.
4. Keep your response under 200 words.
5. Do NOT write code blocks. Plain prose only.

If previous attempts are listed, note what was already tried and why the hypothesis may have changed.

Not every failure is a crash. If stderr starts with `ArtifactVerificationError`, the
script exited 0 but its `experiment/results_<stage>.json` (and, for evaluate,
`experiment/results.json`) is missing fields or contains the wrong values. In that
case, the stderr lists exactly which keys/values are missing — the fix is almost
always a code patch that serialises the metrics computed during the run into the
full required schema (`stage`, `status`, `metrics`, `notes`, plus numeric primary
metric for train/evaluate). Do NOT suggest rerunning until the serialisation is
corrected."""

DEBUG_ANALYZER_USER_TEMPLATE = """Stage: {stage}
File: {code_path}

--- Code (first 80 lines) ---
{code_preview}

--- stdout (tail) ---
{stdout_tail}

--- stderr (tail) ---
{stderr_tail}

--- Debug history (actions already tried this session) ---
{actions_log_block}

Diagnose the failure and suggest one fix."""


# ── Action Decision ───────────────────────────────────────────────────────────
# Given the full conversation history + user message, decide what to do next.

DEBUG_DECISION_SYSTEM = """You are deciding the next debug action for a failing ML stage script.

You have access to:
- The full debug conversation history (prior analyses, user messages, action outcomes)
- The current code and error

You must return a JSON DebugAction with one of:
  action_type = "run_cmd"    — run a shell command (install, inspect env, change interpreter)
  action_type = "patch_code" — rewrite the Python file to fix the bug
  action_type = "abort"      — the problem is unresolvable or the user explicitly asks to stop

For run_cmd:
  - Set `command` to the exact bash command to run (non-interactive, safe, no sudo, no rm -rf)
  - Set `updates_run_cmd = True` ONLY if this command replaces how the stage is invoked going forward
    (e.g. "conda run -n torchenv python experiment/train.py"). False for preparatory commands
    (pip install, wget, env inspection).
  - Example (updates_run_cmd=True): user said "use torchenv conda env" →
    command = "conda run -n torchenv python experiment/train.py"
  - Example (updates_run_cmd=False): missing package →
    command = "pip install torch torchvision"

For patch_code:
  - Set `patch_instruction` to a concise technical instruction for the code patcher
    (e.g. "Replace hardcoded batch size 512 with 64; add try/except around DataLoader init")
  - Do NOT include the code itself here

For abort:
  - Use when: user said abort/stop/cancel, or max turns exceeded, or problem requires human setup

If stderr begins with `ArtifactVerificationError`, the stage ran successfully but
the result JSON files are missing or malformed. Choose `action_type = "patch_code"`.
Put in `patch_instruction` the exact keys/values the stderr says are missing
(e.g. "In evaluate.py, after computing top-1 accuracy, write
experiment/results.json with numeric `test_accuracy`, `metric_name`='top1_accuracy',
`epochs`, and `figures` (list of paths); also expand experiment/results_evaluate.json
to include `stage`, `status`, `metrics` (object with numeric top1_accuracy), `notes`").
Do NOT pick `run_cmd` for artifact-shape problems — the fix is in the Python.

Always fill `reasoning` with 1 sentence explaining why you chose this action.
Incorporate the user's latest message and the full history when deciding."""

DEBUG_DECISION_USER_TEMPLATE = """Stage: {stage}
Workspace: {workspace}
Current command to run stage: {cmd}

--- Full conversation history ---
{history_block}

--- Latest user message ---
{user_message}

Decide the next debug action. Return DebugAction JSON."""


# ── Code Patcher ──────────────────────────────────────────────────────────────
# Rewrites the full stage file based on a patch instruction.

DEBUG_PATCHER_SYSTEM = """You are fixing a failing ML stage Python script.

You will receive:
- The current (broken) code
- A patch_instruction describing exactly what to change
- The stderr/stdout from the last failed run for reference

Rules:
- Return the FULL corrected Python file (no markdown fences, no prose, no explanation)
- Apply only the changes described in patch_instruction; keep everything else identical
- Do not remove existing logic unless it directly causes the error
- The file must be runnable as: python {code_dir}/<stage>.py from workspace root
- Print clear progress to stdout"""

DEBUG_PATCHER_USER_TEMPLATE = """Stage: {stage}
File: {code_path}

Patch instruction:
{patch_instruction}

Current code:
<<<CODE
{current_code}
CODE>>>

Last run stderr (for reference):
{stderr_tail}

Return the complete corrected file contents only."""
