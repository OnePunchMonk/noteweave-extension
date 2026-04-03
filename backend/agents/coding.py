"""
agents/coding.py — Coding agent node.

Generates experiment code using Claude (via claude_stream), then delegates
execution to the VSCode extension over WebSocket:

  1. Send instructions.md as write_file so user can read it
  2. Plan the experiment (structured output → CodePlan)
  3. Generate baseline code → send write_file + run_code → wait exec_result
  4. Iterate up to MAX_ITERATIONS times, improving code each round
  5. Collect result metrics and plot paths from the workspace
"""
from __future__ import annotations

import json

from core.session import registry
from prompts.coding import (
    CODING_SYSTEM,
    PLAN_PROMPT_TEMPLATE,
    BASELINE_CODE_PROMPT,
    IMPROVE_CODE_PROMPT,
)
from schemas.coding import CodePlan
from utils.llm_utils import claude_stream, llm_structured, llm_with_tools

MAX_ITERATIONS = 3
DATA_DIR = "data"  # relative to workspace root


async def coding_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("coding", "Writing and running experiments in your workspace...")

    instructions_md = state.get("instructions_md", "")
    idea = state.get("idea", {})
    workspace = state.get("workspace_path", ".")

    # Step 1 — write instructions.md to workspace so the user can follow along
    await conn.send({
        "type": "write_file",
        "path": "instructions.md",
        "content": instructions_md,
    })

    # Step 2 — dataset discovery via tools
    # The LLM reads instructions.md and calls search_datasets if it needs to
    # find a dataset, then returns a code snippet to load it.
    await conn.stream_text("coding", "Identifying dataset...\n")
    dataset_snippet, _ = await llm_with_tools(
        prompt=(
            f"Read instructions.md and determine the dataset needed.\n"
            f"If instructions.md specifies a dataset explicitly, use read_file to confirm it.\n"
            f"If no dataset is specified, call search_datasets with the research topic.\n"
            f"Return ONLY a Python code snippet (no prose) that downloads/loads the dataset, "
            f"or an empty string if no dataset is needed.\n\n"
            f"instructions.md content:\n{instructions_md[:3000]}"
        ),
        system=(
            "You are a dataset selection assistant. "
            "Use the search_datasets tool to find relevant datasets when instructions.md "
            "does not specify one explicitly. "
            "Return only a Python code snippet or empty string — no explanations."
        ),
        agent="coding",
        conn=conn,
    )

    # Step 3 — plan the experiment
    await conn.stream_text("coding", "Planning experiment structure...\n")
    plan_prompt = PLAN_PROMPT_TEMPLATE.format(instructions_md=instructions_md)
    plan, _ = await llm_structured(
        prompt=plan_prompt,
        response_model=CodePlan,
        system=CODING_SYSTEM,
    )
    await conn.stream_text("coding", f"Plan: {plan.objective}\n")

    # Step 4 — generate and run baseline code
    # Prepend the dataset snippet so run.py automatically downloads the data
    await conn.stream_text("coding", "\nGenerating baseline experiment code...\n")
    baseline_prompt = BASELINE_CODE_PROMPT.format(
        plan_json=plan.model_dump_json(indent=2),
        instructions_md=instructions_md,
        dataset_snippet=dataset_snippet or "# No specific dataset — use synthetic data.",
    )
    code = await claude_stream(
        messages=[{"role": "user", "content": baseline_prompt}],
        system=CODING_SYSTEM,
    )
    code = _extract_code(code)

    exec_result = await _run_code_in_extension(conn, workspace, code, iteration=0)
    prev_stdout = exec_result.get("stdout", "")
    prev_stderr = exec_result.get("stderr", "")

    # Step 4 — improvement iterations
    for i in range(1, MAX_ITERATIONS):
        if exec_result.get("exit_code", 0) != 0:
            await conn.stream_text("coding", f"\nFixing errors from iteration {i}...\n")
        else:
            await conn.stream_text("coding", f"\nIteration {i+1}: adding variation {i}...\n")

        improve_prompt = IMPROVE_CODE_PROMPT.format(
            prev_code=code,
            stdout=prev_stdout[:2000],
            stderr=prev_stderr[:500],
            instructions_md=instructions_md,
            iteration=i,
            max_iterations=MAX_ITERATIONS,
        )
        code = await claude_stream(
            messages=[{"role": "user", "content": improve_prompt}],
            system=CODING_SYSTEM,
        )
        code = _extract_code(code)
        exec_result = await _run_code_in_extension(conn, workspace, code, iteration=i)
        prev_stdout = exec_result.get("stdout", "")
        prev_stderr = exec_result.get("stderr", "")

    # Step 5 — request results.json and figure paths from extension
    await conn.send({"type": "request_file", "path": "results.json"})
    results_msg = await conn.file_queue.get()
    try:
        experiment_results = json.loads(results_msg.get("content", "{}"))
    except json.JSONDecodeError:
        experiment_results = {}

    await conn.send({"type": "request_plots"})
    plots_msg = await conn.file_queue.get()
    plots: list[str] = plots_msg.get("paths", [])

    await conn.stream_text("coding", f"\nExperiments complete. Results: {list(experiment_results.keys())}")

    return {
        **state,
        "dataset_snippet":      dataset_snippet,
        "experiment_results":   experiment_results,
        "plots":                plots,
        "last_completed_agent": "coding",
        "completed_stages": state.get("completed_stages", []) + ["coding"],
    }


# ── Helpers ────────────────────────────────────────────────────────────────────

async def _run_code_in_extension(
    conn, workspace: str, code: str, iteration: int
) -> dict:
    """Send write_file + run_code to extension, await exec_result."""
    filename = "run.py"
    await conn.send({"type": "write_file", "path": filename, "content": code})
    await conn.send({
        "type": "run_code",
        "command": f"python {filename}",
        "cwd": workspace,
        "iteration": iteration,
    })
    result = await conn.wait_exec_result(timeout=300.0)
    exit_code = result.get("exit_code", 0)
    status = "✓" if exit_code == 0 else f"✗ (exit {exit_code})"
    await conn.stream_text("coding", f"  Run {iteration}: {status}\n")
    return result


def _extract_code(text: str) -> str:
    """Extract Python code from triple-backtick block if present."""
    import re
    match = re.search(r"```(?:python)?\n(.*?)```", text, re.DOTALL)
    return match.group(1).strip() if match else text.strip()
