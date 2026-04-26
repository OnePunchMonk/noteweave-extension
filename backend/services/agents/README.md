# Execution agent and interactive debug loop

This document describes how the **execution** agent runs ML-style pipelines in the user’s workspace (via the VS Code extension’s client-side tools) and how the **debug loop** recovers from failing stage scripts with GPT + human-in-the-loop guidance.

## High-level flow

1. **Context** — Load `.noteweave/*.md`, optionally filter irrelevant files (GPT + optional user confirm).
2. **Planning** — GPT produces an `ExecutionSpec` (task, data, metrics, gaps) and a Mermaid flow; saved to `.noteweave/execution_flow.md`.
3. **Codegen (no execution yet)** — GPT generates:
   - a **retrieval** bash command,
   - `experiment/process_data.py`, `experiment/train.py`, `experiment/evaluate.py`,
   - `experiment/run_all.sh` (end-to-end script for the user).
4. **Approval** — User sees the shell script and must confirm before any training/data commands run.
5. **Execution** — Retrieval bash, then each Python stage in order. Progress is streamed and persisted.
6. **On failure** — The **debug loop** (separate LangGraph) takes over for that stage until success, explicit abort, or max turns.
7. **Report** — GPT writes `.noteweave/context_execution.md` and progress/debug sidecar files are cleaned up.

Relevant entrypoint: [`execution.py`](execution.py) (`ExecutionAgent.run` → compiled LangGraph).

## Main graph (`ExecutionAgent`)

| Node | Role |
|------|------|
| `load_context` | Lists/reads `.noteweave/*.md`, creates `experiment/` and `data/`, may offer **resume** if a previous run halted (see below). |
| `filter_context` | GPT shortlists which md files matter; may `ask_user` if files would be dropped. |
| `planner` | Structured `ExecutionSpec` + flowchart. |
| `generate_all_code` | Retrieval command + three stage files + `run_all.sh`; streams previews. |
| `ask_approval` | `ask_user` with full script; `yes` / `no`. |
| `retrieval` | Runs the pre-generated retrieval command via client `bash`. |
| `execute_process_data` / `execute_train` / `execute_evaluate` | Each runs `python experiment/<stage>.py` (after `cd` into workspace). |
| `report` | Final markdown summary + progress cleanup. |

Edges use `_route_after_stage` / `_route_after_approval` / `_route_after_load_context` so failures jump to `report` (with errors) and **resume** can skip straight to a later stage.

## Code generation vs execution

- **Before approval**, nothing “heavy” runs except mkdir and file writes from codegen.
- **After approval**, the same files the user saw are executed. Changing the interpreter (e.g. conda) is expected to happen inside the **debug loop**, not by silently regenerating the whole pipeline.

## Interactive debug loop (`DebugLoop`)

Module: [`debug_loop.py`](debug_loop.py). Prompts: [`prompts/debug_loop.py`](prompts/debug_loop.py).

When a stage’s first `python experiment/<stage>.py` exits non-zero, `ExecutionAgent._execute_stage` calls `DebugLoop.run(stdout, stderr, exit_code)` instead of a silent auto-fixer.

### Subgraph (conceptual)

1. **`analyze_error`** — GPT writes a short diagnosis (streamed). If `actions_log` is non-empty, a **debug history** block is shown first.
2. **`ask_user`** — User can give concrete guidance (“use `conda run -n torchenv …`”, “install torch”, “abort”, etc.).
3. **`decide_action`** — GPT returns structured `DebugAction`: `run_cmd`, `patch_code`, or `abort`.
4. **`execute_cmd`** (if `run_cmd`) — Command is **safety-checked** (same patterns as the main agent: no `sudo`, `rm -rf`, etc.), then run via client `bash`.
   - **`updates_run_cmd: false`** — e.g. `pip install …`. Then **`run_stage`** re-runs the stage with the **current** `cmd` (default: `cd "<workspace>" && python experiment/<stage>.py`).
   - **`updates_run_cmd: true`** — The command **is** the new way to run the stage (e.g. `conda run -n env python experiment/train.py`). That command’s stdout/stderr/exit code **replace** this turn’s stage result; `cmd` in state is updated for all following retries. If exit code is **0**, the subgraph ends immediately (**resolved**).
5. **`patch_code`** (if `patch_code`) — GPT rewrites the **full** stage file from `patch_instruction` + current code + stderr; file is written via client `write_file`; then **`run_stage`** runs again.
6. **`run_stage`** — Runs `state["cmd"]`. Exit `0` → **resolved**; else loop back to **`analyze_error`** (subject to max turns).

Max turns default to **10** (counted on actions that bump `turn`, e.g. `execute_cmd` / `patch_code`). Explicit **abort** words in the debug `ask_user` step: `abort`, `stop`, `cancel`, `quit` (plain `no` is **not** treated as abort so users can answer guidance safely).

### Persistence (debug)

After meaningful updates, state is saved to:

`.noteweave/debug_<stage>.json`

Fields include `code`, `cmd`, `history`, `actions_log`, `turn`. On successful resolution, the file is overwritten with a small `{"status": "resolved", ...}` marker. Resolved markers are **ignored** when starting a new debug session so a stale file does not hijack a fresh failure.

The execution **report** node also writes cleared markers for `process_data`, `train`, and `evaluate` debug files.

## Execution progress and resume

### Progress file

Path: **`.noteweave/execution_progress.json`**

Written when:

- Codegen finishes (snapshot of spec, scripts, `generated_code`, `stage_progress`),
- Each tracked stage moves **running → done/failed** (see `_mark_execution_stage` in `execution.py`).

Payload includes `overall_status: "in_progress"`, `task`, `spec`, `run_script`, `retrieval_cmd`, `generated_code`, `artifacts`, and `stages` (per-stage status, timestamps, attempts, short error summary).

The UI gets a markdown **Execution progress** table after each update.

### Resume

If `load_context` finds `overall_status == "in_progress"`, it asks: **resume** or **restart**.

- **Resume** — Restores `spec`, flow, generated code, retrieval command, run script, artifacts, and `stage_progress`, sets `approved=True`, and sets `resume_from` to the first stage whose status is not `done`. The main graph routes **after `load_context`** directly to `retrieval` or the appropriate `execute_*` node, skipping filter, planner, codegen, and approval.
- **Restart** (or any non-resume answer) — Overwrites the progress file with `{"overall_status": "none"}` so the next run starts clean.

### Cleanup

On **`report`**, `execution_progress.json` is set to `{"overall_status": "done"}` and debug sidecars are cleared for the three code stages.

## Key files

| File | Purpose |
|------|---------|
| [`execution.py`](execution.py) | `ExecutionAgent`, main LangGraph, progress + resume, `_execute_stage` → `DebugLoop`. |
| [`debug_loop.py`](debug_loop.py) | `DebugLoop`, `DebugAction`, debug LangGraph, tool wrappers, `.noteweave/debug_*.json` I/O. |
| [`prompts/execution.py`](prompts/execution.py) | Planner, stages, retrieval, context filter, report prompts. |
| [`prompts/debug_loop.py`](prompts/debug_loop.py) | Analyzer, decision (structured), patcher prompts. |

## Dependencies

The main and debug graphs both use **LangGraph** (imported lazily where needed so workers without those wheels still import the module). Install per backend `requirements.txt` (e.g. `uv pip install -r requirements.txt` into the same interpreter that runs RQ workers).

## Result files (`experiment/results*.json`)

Stages are instructed to write **`experiment/results_<stage>.json`**. The **evaluate** stage must also write **`experiment/results.json`** (canonical summary: metrics, optional figure paths). The **report** node reads these files from disk and passes their contents to the report LLM (in addition to bash stdout/stderr tails), so metrics appear in the sidebar even when the extension captures empty tails.

## Operational tips

- Prefer fixing environment issues with **`run_cmd`** and code bugs with **`patch_code`**; use **`updates_run_cmd: true`** when the fix is “run this stage with a different Python/conda invocation.”
- If a worker dies mid-debug, reopen the same workspace run: persisted **debug** JSON restores history; persisted **execution** JSON enables **resume** from the last incomplete stage.
