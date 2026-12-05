"""
agents/execution.py — Execution pipeline entry (LangGraph + LangChain core).

LangGraph / langchain_core are imported only when a run starts, so the module
and ExecutionAgent class always load in the RQ worker even if those wheels are
not installed in that interpreter (we fail at run() with a clear error).

The graph drives retrieval → process → train → evaluate using GPT for planning
and codegen, client-side tools for execution, and `DebugLoop` for interactive
debugging when a stage script fails. Progress is persisted under
`.noteweave/execution_progress.json` for resume after halts.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from typing import TypedDict

from pydantic import BaseModel, Field

from core.logger import get_logger
from services.agents.debug_loop import DebugLoop
from services.agents.prompts.execution import (
    CONTEXT_FILTER_SYSTEM,
    CONTEXT_FILTER_USER_TEMPLATE,
    PLANNER_SYSTEM,
    PLANNER_USER_TEMPLATE,
    REPORT_SYSTEM,
    REPORT_USER_TEMPLATE,
    RETRIEVAL_SYSTEM,
    RETRIEVAL_USER_TEMPLATE,
    STAGE_SYSTEM,
    STAGE_USER_TEMPLATE,
)
from services.agents.types import AgentResult
from services.llm.client import LLM
from utils.llm_utils import GENERAL_MODEL
from core.byok_context import pick_infra_model

log = get_logger(__name__)


# ── Workspace layout ─────────────────────────────────────────────────────────
#
# All generated code lives under CODE_DIR/ and all downloaded datasets under
# DATA_DIR/, both relative to the user's workspace root. Both dirs are created
# up-front so every subsequent write/bash step has a predictable target.

CODE_DIR = "experiment"
DATA_DIR = "data"
PROGRESS_FILE = ".noteweave/execution_progress.json"
EXEC_TRACK_STAGES = ("retrieval", "process_data", "train", "evaluate")

# Maximum patch/retry cycles when a stage exits 0 but its result JSON
# does not match the schema required by STAGE_SYSTEM.
ARTIFACT_VERIFY_MAX_CYCLES = 3
ARTIFACT_REQUIRED_KEYS = ("stage", "status", "metrics", "notes")
ARTIFACT_NUMERIC_STAGES = ("train", "evaluate")


# ── Spec returned by the planner LLM ─────────────────────────────────────────


class ContextFilterDecision(BaseModel):
    """GPT's call on which .noteweave/*.md files are relevant to this query."""

    keep_files: list[str] = Field(
        default_factory=list,
        description="Filenames (relative to .noteweave/) that should be loaded into planner context.",
    )
    discard_reasons: dict[str, str] = Field(
        default_factory=dict,
        description="filename -> one-line reason for each dropped file.",
    )
    needs_user_confirm: bool = Field(
        default=False,
        description="True when at least one file is being dropped (UI should confirm).",
    )


class ExecutionSpec(BaseModel):
    task: str = Field(default="", description="Concise description of the ML task.")
    data_source: str = Field(
        default="",
        description="Dataset name / loader (e.g. 'torchvision.MNIST', 'huggingface:imdb', 'kaggle:...').",
    )
    data_url: str = Field(
        default="",
        description="Direct download URL if specified; empty otherwise.",
    )
    preprocess: str = Field(default="", description="Preprocessing steps in one sentence.")
    model: str = Field(default="", description="Model family / architecture.")
    metric: str = Field(default="", description="Primary metric (e.g. accuracy, F1).")
    training: str = Field(default="", description="Training config one-liner (epochs, batch, lr).")
    flow: str = Field(default="", description="Mermaid flowchart string (no code fences).")
    gaps: list[str] = Field(default_factory=list, description="Fields that were not specified in plan.md.")


# ── Graph state ──────────────────────────────────────────────────────────────


class ExecutionState(TypedDict, total=False):
    task: str
    workspace: str
    plan_md: str
    extra_md: dict
    discarded: dict  # filename -> reason for files filtered out this run
    spec: dict
    flow: str
    # Code generation phase (before execution)
    generated_code: dict   # stage -> code string (set by generate_all_code)
    retrieval_cmd: str     # bash cmd for data retrieval (set by generate_all_code)
    run_script: str        # full shell script shown to user (set by generate_all_code)
    # Approval phase
    approved: bool
    approval_answer: str
    # Execution phase
    artifacts: dict
    errors: list
    fatal: bool
    # Progress tracking (persisted to .noteweave/execution_progress.json)
    stage_progress: dict   # stage -> StageStatus dict
    resume_from: str       # if set, skip completed stages up to this one


# ── Bash safety ──────────────────────────────────────────────────────────────

_BAD_PATTERNS = [
    r"\brm\s+-rf\b",
    r"\bsudo\b",
    r":\(\)\s*\{",  # fork bomb
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r">\s*/dev/sd",
]


def _is_safe_bash(cmd: str) -> tuple[bool, str]:
    for pat in _BAD_PATTERNS:
        if re.search(pat, cmd):
            return False, f"Blocked: command matched unsafe pattern {pat!r}"
    return True, ""


def _wrap_cd(cmd: str, workspace: str) -> str:
    """Every bash command runs with workspace as cwd."""
    safe_ws = workspace.replace('"', '\\"')
    return f'cd "{safe_ws}" && {cmd}'


# ── Output cleanup ───────────────────────────────────────────────────────────

_FENCE_RE = re.compile(r"^```(?:python|bash|sh)?\s*\n?|\n?```\s*$", re.MULTILINE)


def _strip_fences(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = _FENCE_RE.sub("", s)
    return s.strip()


def _tail(text: str, n: int = 2000) -> str:
    s = text or ""
    if len(s) <= n:
        return s
    return "…\n" + s[-n:]


def _fresh_stage_progress() -> dict[str, dict]:
    def pend() -> dict:
        return {
            "status": "pending",
            "start_time": None,
            "end_time": None,
            "exit_code": None,
            "attempts": 0,
            "error_summary": "",
        }

    return {s: pend() for s in EXEC_TRACK_STAGES}


def _format_progress_table(stage_progress: dict) -> str:
    lines = [
        "| Stage | Status | Duration | Attempts | Notes |",
        "|---|---|:---:|---:|---|",
    ]
    sym = {"pending": "○", "running": "▶", "done": "✓", "failed": "✗", "skipped": "—"}
    for name in EXEC_TRACK_STAGES:
        st = stage_progress.get(name, {})
        status = st.get("status", "pending")
        attempts = int(st.get("attempts", 0))
        err = (st.get("error_summary") or "")[:80].replace("|", "\\|")
        s_t, e_t = st.get("start_time"), st.get("end_time")
        dur = "—"
        if s_t is not None and e_t is not None:
            dur = f"{float(e_t) - float(s_t):.1f}s"
        elif s_t is not None:
            dur = "…"
        ecx = st.get("exit_code")
        note = err or ("" if ecx is None else f"exit {ecx}")
        lines.append(
            f"| {name} | {sym.get(status, status)} {status} | {dur} | {attempts} | {note} |"
        )
    return "\n".join(lines) + "\n"


def _execution_progress_payload(state: ExecutionState) -> dict:
    return {
        "overall_status": "in_progress",
        "task": state.get("task", ""),
        "spec": state.get("spec", {}),
        "run_script": state.get("run_script", ""),
        "retrieval_cmd": state.get("retrieval_cmd", ""),
        "generated_code": state.get("generated_code", {}),
        "artifacts": state.get("artifacts", {}),
        "stages": state.get("stage_progress") or _fresh_stage_progress(),
    }


def _resume_stage_from_stages(stages: dict) -> str | None:
    """First stage that is not `done` — where execution should resume."""
    for name in EXEC_TRACK_STAGES:
        st = stages.get(name) or {}
        if st.get("status") != "done":
            return name
    return None


def _build_run_script(workspace: str, retrieval_cmd: str) -> str:
    """Return a ready-to-run bash script that mirrors the LangGraph execution order."""
    safe_ws = workspace.replace("'", "'\\''")
    retrieval_block = retrieval_cmd or f"# No retrieval command — data may already be present"
    return f"""#!/usr/bin/env bash
set -euo pipefail
cd '{safe_ws}'

echo "=== [1/4] Retrieval ==="
{retrieval_block}

echo "=== [2/4] Process data ==="
python {CODE_DIR}/process_data.py

echo "=== [3/4] Train ==="
python {CODE_DIR}/train.py

echo "=== [4/4] Evaluate ==="
python {CODE_DIR}/evaluate.py

echo "=== Done ==="
"""


def _dependency_help(exc: Exception) -> str:
    return (
        "The execution graph needs `langgraph`, `langchain-core`, and `openai` "
        f"in the Python that runs RQ jobs (this interpreter: {sys.executable}). "
        f"Import failed: {exc!r}. "
        "Install into that exact interpreter, e.g. "
        "`uv pip install -r requirements.txt --python .venv/bin/python`, then restart the backend."
    )


# ── The agent ────────────────────────────────────────────────────────────────


class ExecutionAgent:
    name = "execution"

    STAGES_WITH_CODE = ("process_data", "train", "evaluate")
    BASH_TIMEOUT_S = 600  # upper bound; client caps each exec at its own limit

    def __init__(self, session) -> None:
        self.session = session

    # ── public entrypoint (called by pipeline.py) ────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        workspace = (self.session.workspace_path or ".").strip() or "."
        t0 = time.monotonic()
        log.info(
            "execution.start",
            agent=self.name,
            workspace=workspace,
            task_chars=len(task or ""),
        )
        try:
            app = self._build_graph()
        except ImportError as e:
            log.error("execution.deps_missing", error=repr(e), python=sys.executable)
            return AgentResult(error=_dependency_help(e))

        initial: ExecutionState = {
            "task": task,
            "workspace": workspace,
            "plan_md": "",
            "extra_md": {},
            "discarded": {},
            "spec": {},
            "flow": "",
            "generated_code": {},
            "retrieval_cmd": "",
            "run_script": "",
            "approved": False,
            "approval_answer": "",
            "artifacts": {},
            "errors": [],
            "fatal": False,
            "stage_progress": _fresh_stage_progress(),
            "resume_from": "",
        }

        try:
            out = await app.ainvoke(initial)
        except Exception as exc:
            log.exception("execution.graph_failed", error=repr(exc))
            return AgentResult(error=f"Execution graph failed: {exc}")

        dur_ms = int((time.monotonic() - t0) * 1000)
        stages_ok = [k for k, v in (out.get("artifacts") or {}).items()
                     if isinstance(v, dict) and v.get("exit_code", 0) == 0]
        log.info(
            "execution.finished",
            agent=self.name,
            duration_ms=dur_ms,
            fatal=bool(out.get("fatal")),
            approved=bool(out.get("approved")),
            stages_ok=stages_ok,
            error_count=len(out.get("errors") or []),
        )

        if out.get("fatal") and out.get("errors"):
            return AgentResult(
                output={"spec": out.get("spec", {}), "artifacts": out.get("artifacts", {})},
                error=out["errors"][-1],
            )
        return AgentResult(
            output={"spec": out.get("spec", {}), "artifacts": out.get("artifacts", {})}
        )

    # ── graph wiring (lazy: langgraph imported here) ─────────────────────────

    def _build_graph(self):
        from langgraph.graph import END, START, StateGraph

        g = StateGraph(ExecutionState)
        g.add_node("load_context", self._n_load_context)
        g.add_node("filter_context", self._n_filter_context)
        g.add_node("planner", self._n_planner)
        g.add_node("generate_all_code", self._n_generate_all_code)
        g.add_node("ask_approval", self._n_ask_approval)
        g.add_node("retrieval", self._n_retrieval)
        g.add_node("execute_process_data", self._n_execute_process_data)
        g.add_node("execute_train", self._n_execute_train)
        g.add_node("execute_evaluate", self._n_execute_evaluate)
        g.add_node("report", self._n_report)

        g.add_edge(START, "load_context")
        g.add_conditional_edges(
            "load_context",
            self._route_after_load_context,
            {
                "normal": "filter_context",
                "retrieval": "retrieval",
                "execute_process_data": "execute_process_data",
                "execute_train": "execute_train",
                "execute_evaluate": "execute_evaluate",
            },
        )
        g.add_edge("filter_context", "planner")
        g.add_conditional_edges(
            "planner",
            self._route_after_stage,
            {"continue": "generate_all_code", "abort": "report"},
        )
        g.add_conditional_edges(
            "generate_all_code",
            self._route_after_stage,
            {"continue": "ask_approval", "abort": "report"},
        )
        g.add_conditional_edges(
            "ask_approval",
            self._route_after_approval,
            {"approved": "retrieval", "denied": "report"},
        )
        for src, dst in (
            ("retrieval", "execute_process_data"),
            ("execute_process_data", "execute_train"),
            ("execute_train", "execute_evaluate"),
            ("execute_evaluate", "report"),
        ):
            g.add_conditional_edges(
                src,
                self._route_after_stage,
                {"continue": dst, "abort": "report"},
            )
        g.add_edge("report", END)
        return g.compile()

    # ── routing helpers ──────────────────────────────────────────────────────

    def _route_after_approval(self, state: ExecutionState) -> str:
        return "approved" if state.get("approved") else "denied"

    def _route_after_stage(self, state: ExecutionState) -> str:
        return "abort" if state.get("fatal") else "continue"

    def _route_after_load_context(self, state: ExecutionState) -> str:
        rf = (state.get("resume_from") or "").strip()
        if not rf:
            return "normal"
        if rf == "retrieval":
            return "retrieval"
        if rf == "process_data":
            return "execute_process_data"
        if rf == "train":
            return "execute_train"
        if rf == "evaluate":
            return "execute_evaluate"
        return "normal"

    async def _persist_execution_progress_from_state(self, state: ExecutionState) -> None:
        try:
            await self._write_file(
                PROGRESS_FILE,
                json.dumps(_execution_progress_payload(state), indent=2),
            )
        except Exception as exc:
            log.warning("execution.progress.persist_failed", error=repr(exc))

    async def _mark_execution_stage(
        self,
        state: ExecutionState,
        stage: str,
        status: str,
        *,
        exit_code: int | None = None,
        error_summary: str = "",
    ) -> dict:
        sp = dict(state.get("stage_progress") or _fresh_stage_progress())
        base = _fresh_stage_progress()[stage]
        cur = dict(sp.get(stage, base))
        now = time.monotonic()
        if status == "running":
            cur["status"] = "running"
            cur["start_time"] = now
            cur["attempts"] = int(cur.get("attempts", 0)) + 1
        elif status == "done":
            cur["status"] = "done"
            cur["end_time"] = now
            if exit_code is not None:
                cur["exit_code"] = exit_code
            cur["error_summary"] = error_summary
        elif status == "failed":
            cur["status"] = "failed"
            cur["end_time"] = now
            if exit_code is not None:
                cur["exit_code"] = exit_code
            cur["error_summary"] = error_summary or f"exit {exit_code}"
        elif status == "skipped":
            cur["status"] = "skipped"
            cur["end_time"] = now
        sp[stage] = cur
        merged: ExecutionState = {**state, "stage_progress": sp}
        await self._persist_execution_progress_from_state(merged)
        await self.session.send_stream(
            self.name,
            "**Execution progress**:\n" + _format_progress_table(sp) + "\n",
        )
        log.info("execution.progress.stage", stage=stage, status=status)
        return {"stage_progress": sp}

    # ── nodes ────────────────────────────────────────────────────────────────

    async def _n_load_context(self, state: ExecutionState) -> dict:
        log.info("execution.node.start", node="load_context")
        await self.session.send_stream(self.name, "Scanning .noteweave/ for plan + context…\n")

        names_raw = await self._list_files(".noteweave")
        md_files = [n for n in names_raw.splitlines() if n.endswith(".md")]
        md_files.sort()

        plan_md = ""
        extra: dict[str, str] = {}
        for name in md_files:
            content = await self._read_file(f".noteweave/{name}", limit=20000)
            if not content or content.startswith("(file empty"):
                continue
            if name == "plan.md":
                plan_md = content
            else:
                extra[name] = content

        log.info(
            "execution.context.loaded",
            plan_chars=len(plan_md),
            extra_files=list(extra.keys()),
            extra_chars_total=sum(len(v) for v in extra.values()),
        )

        summary = (
            f"  - plan.md: {'found ' + str(len(plan_md)) + ' chars' if plan_md else 'NOT found'}\n"
            + "".join(f"  - {n}: {len(c)} chars\n" for n, c in extra.items())
        )
        await self.session.send_stream(self.name, f"Context loaded:\n{summary}\n")

        # Create dedicated dirs for generated code and downloaded data so every
        # later stage writes to a predictable location under the workspace.
        prep_cmd = _wrap_cd(f"mkdir -p {CODE_DIR} {DATA_DIR}", state["workspace"])
        ok, reason = _is_safe_bash(prep_cmd)
        if ok:
            log.info("execution.prep.dirs", code_dir=CODE_DIR, data_dir=DATA_DIR)
            await self.session.send_stream(
                self.name,
                f"Preparing workspace dirs: `{CODE_DIR}/` (code) and `{DATA_DIR}/` (data).\n",
            )
            await self._bash(prep_cmd)
        else:
            log.warning("execution.prep.blocked", reason=reason)

        out: dict = {"plan_md": plan_md, "extra_md": extra}

        raw_prog = await self._read_file(PROGRESS_FILE, limit=48000)
        if raw_prog and not raw_prog.startswith("(file"):
            try:
                pdata = json.loads(raw_prog)
            except Exception:
                pdata = None
            if isinstance(pdata, dict) and pdata.get("overall_status") == "in_progress":
                stages = pdata.get("stages") or {}
                halted = _resume_stage_from_stages(stages)
                if halted:
                    await self.session.send_stream(
                        self.name,
                        f"A previous execution halted mid-run (next incomplete stage: `{halted}`).\n"
                        "Reply **`resume`** to continue from there, or **`restart`** to discard "
                        "saved progress and start a fresh planning run.\n",
                    )
                    await self.session.send_action(
                        self.name,
                        "ask_user",
                        {"question": "Resume previous execution or restart?", "kind": "free"},
                    )
                    ans = (await self.session.wait_user_answer(timeout=900) or "").strip().lower()
                    if ans in {"resume", "continue", "yes", "y", "ok", "go"}:
                        spec = pdata.get("spec") or {}
                        flow_val = spec.get("flow", "") if isinstance(spec, dict) else ""
                        out.update(
                            {
                                "resume_from": halted,
                                "spec": spec,
                                "flow": flow_val or state.get("flow", ""),
                                "generated_code": pdata.get("generated_code") or {},
                                "retrieval_cmd": pdata.get("retrieval_cmd", ""),
                                "run_script": pdata.get("run_script", ""),
                                "artifacts": pdata.get("artifacts", {}),
                                "stage_progress": stages or _fresh_stage_progress(),
                                "approved": True,
                            }
                        )
                        log.info("execution.progress.resume", resume_from=halted)
                    else:
                        await self._write_file(
                            PROGRESS_FILE, json.dumps({"overall_status": "none"})
                        )
                        log.info("execution.progress.restart_or_unknown", answer_preview=ans[:40])

        return out

    async def _n_filter_context(self, state: ExecutionState) -> dict:
        """Quiet per-query relevance filter.

        Always re-runs against the current task text — never consults a cache or
        the previous run's decision. When GPT wants to drop files, the user is
        asked once to confirm/override the shortlist. When GPT keeps everything,
        no prompt fires and execution moves straight to the planner.
        """
        plan_md = state.get("plan_md", "") or ""
        extra_md: dict[str, str] = dict(state.get("extra_md") or {})

        candidates: dict[str, str] = {}
        if plan_md.strip():
            candidates["plan.md"] = plan_md
        for name, content in extra_md.items():
            if (content or "").strip():
                candidates[name] = content

        # 0 or 1 files: nothing to filter, stay quiet.
        if len(candidates) <= 1:
            log.debug(
                "execution.context.filter.skip",
                reason="not_enough_candidates",
                candidate_count=len(candidates),
            )
            return {}

        task = state.get("task", "") or ""
        log.info(
            "execution.context.filter.start",
            candidate_files=list(candidates.keys()),
            task_preview=task[:120],
        )

        previews_block = "\n\n".join(
            f"### {name}\n{(content or '')[:400]}" for name, content in candidates.items()
        )
        user_prompt = CONTEXT_FILTER_USER_TEMPLATE.format(
            task=task or "(empty task)",
            previews_block=previews_block,
        )

        try:
            decision = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.1).structured(
                system=CONTEXT_FILTER_SYSTEM,
                user=user_prompt,
                response_model=ContextFilterDecision,
                label="execution.context_filter",
            )
        except Exception as exc:
            # Fail-open: on LLM error, keep everything. Filter is an optimization,
            # not a gate; the user-approval step still protects the actual run.
            log.warning("execution.context.filter.llm_failed", error=repr(exc))
            await self.session.send_stream(
                self.name,
                "Context filter unavailable (keeping all md files for this query).\n",
            )
            return {}

        candidate_set = set(candidates.keys())
        # Only trust filenames GPT saw; drop any hallucinations.
        proposed_keep = [f for f in decision.keep_files if f in candidate_set]
        proposed_drop = sorted(candidate_set - set(proposed_keep))
        reasons = {k: v for k, v in decision.discard_reasons.items() if k in candidate_set}

        log.info(
            "execution.context.filter.decided",
            keep=proposed_keep,
            discard=proposed_drop,
            reasons=reasons,
            needs_user_confirm=bool(proposed_drop),
        )

        # Quiet path: GPT kept everything — no ask_user, single short stream line.
        if not proposed_drop:
            await self.session.send_stream(
                self.name,
                f"Kept all {len(candidate_set)} md file(s) for this query.\n",
            )
            log.info(
                "execution.context.filtered",
                plan_included="plan.md" in candidate_set,
                extra_files=sorted(candidate_set - {"plan.md"}),
                discarded_count=0,
            )
            return {}

        # GPT wants to drop at least one file — ask the user once to confirm.
        keep_lines = "\n".join(f"- {f}" for f in proposed_keep) or "- (none)"
        drop_lines = "\n".join(f"- {f}: {reasons.get(f, 'not relevant')}" for f in proposed_drop)
        question = (
            "Based on your query, some `.noteweave/*.md` files look unrelated.\n\n"
            "Proposed to KEEP:\n"
            f"{keep_lines}\n\n"
            "Proposed to DISCARD:\n"
            f"{drop_lines}\n\n"
            "Reply `yes` to accept, `all` to keep every file, `none` to drop every file, "
            "or a comma-separated list of filenames to keep."
        )
        await self.session.send_action(
            self.name, "ask_user", {"question": question, "kind": "free"}
        )
        reply = (await self.session.wait_user_answer(timeout=1800)) or ""
        reply_norm = reply.strip().lower()

        user_override = False
        if reply_norm in {"", "yes", "y", "ok", "accept", "go"}:
            final_keep = set(proposed_keep)
        elif reply_norm == "all":
            final_keep = candidate_set
            user_override = True
        elif reply_norm == "none":
            final_keep = set()
            user_override = True
        elif "," in reply or reply_norm in {n.lower() for n in candidates}:
            requested = {p.strip() for p in reply.split(",") if p.strip()}
            # Match case-insensitively against candidate names.
            name_by_lower = {n.lower(): n for n in candidates}
            final_keep = {name_by_lower[p.lower()] for p in requested if p.lower() in name_by_lower}
            user_override = final_keep != set(proposed_keep)
        else:
            # Safe default: accept GPT's shortlist.
            final_keep = set(proposed_keep)

        new_plan_md = plan_md if "plan.md" in final_keep else ""
        new_extra_md = {k: v for k, v in extra_md.items() if k in final_keep}
        discarded = {
            name: reasons.get(name, "dropped by user")
            for name in (candidate_set - final_keep)
        }

        log.info(
            "execution.context.filter.confirmed",
            final_keep=sorted(final_keep),
            user_override=user_override,
            reply_preview=reply[:60],
        )
        log.info(
            "execution.context.filtered",
            plan_included="plan.md" in final_keep,
            extra_files=sorted(final_keep - {"plan.md"}),
            discarded_count=len(discarded),
        )

        await self.session.send_stream(
            self.name,
            f"Context filter: keeping {sorted(final_keep) or 'nothing'}; "
            f"dropping {sorted(discarded.keys()) or 'nothing'}.\n",
        )

        return {
            "plan_md": new_plan_md,
            "extra_md": new_extra_md,
            "discarded": discarded,
        }

    async def _n_planner(self, state: ExecutionState) -> dict:
        log.info("execution.node.start", node="planner")
        await self.session.send_stream(self.name, "Planning execution (GPT)…\n")

        extra_block = "\n\n".join(
            f"### {name}\n{content}" for name, content in (state.get("extra_md") or {}).items()
        ) or "(none)"

        user = PLANNER_USER_TEMPLATE.format(
            task=state.get("task", ""),
            plan_md=state.get("plan_md") or "(plan.md not found — infer everything)",
            extra_md_block=extra_block,
        )

        t0 = time.monotonic()
        try:
            spec_obj = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).structured(
                system=PLANNER_SYSTEM,
                user=user,
                response_model=ExecutionSpec,
                label="execution.planner",
            )
        except Exception as exc:
            log.exception("execution.planner.failed", error=repr(exc))
            return {
                "errors": list(state.get("errors", [])) + [f"Planner LLM failed: {exc}"],
                "fatal": True,
            }

        spec = spec_obj.model_dump()
        flow = spec.get("flow", "") or _default_flow()
        log.info(
            "execution.planner.done",
            duration_ms=int((time.monotonic() - t0) * 1000),
            task=spec.get("task", "")[:120],
            data_source=spec.get("data_source", "")[:120],
            metric=spec.get("metric", "")[:80],
            gaps=spec.get("gaps", []),
            flow_chars=len(flow),
        )

        # Persist flow for the user and as a restartable artifact
        flow_md = f"# Execution flow\n\n```mermaid\n{flow.strip()}\n```\n"
        await self._write_file(".noteweave/execution_flow.md", flow_md)

        spec_preview = json.dumps({k: v for k, v in spec.items() if k != "flow"}, indent=2)
        await self.session.send_stream(
            self.name,
            f"Flow chart:\n\n```mermaid\n{flow.strip()}\n```\n\n"
            f"Spec:\n```json\n{spec_preview}\n```\n",
        )
        return {"spec": spec, "flow": flow}

    async def _n_generate_all_code(self, state: ExecutionState) -> dict:
        """Generate retrieval command + all stage code files BEFORE asking for approval.

        Nothing is executed here. The user sees a full preview and a ready-to-run
        shell script, then decides whether to proceed.
        """
        log.info("execution.node.start", node="generate_all_code")
        spec = state.get("spec", {})
        workspace = state["workspace"]

        await self.session.send_stream(self.name, "## Generating code\n\n")

        # ── Step 1: retrieval command ─────────────────────────────────────────
        await self.session.send_stream(self.name, "**Step 1/4 — Retrieval command** (GPT)…\n")
        retrieval_cmd_raw = await self._llm_retrieval_cmd(state)
        if retrieval_cmd_raw is None:
            return self._fail(state, "generate_all_code", "Could not generate retrieval command.")
        await self.session.send_stream(
            self.name, f"```bash\n{retrieval_cmd_raw}\n```\n\n"
        )

        # ── Steps 2-4: stage code ─────────────────────────────────────────────
        generated_code: dict[str, str] = {}
        for i, stage in enumerate(self.STAGES_WITH_CODE, start=2):
            await self.session.send_stream(
                self.name, f"**Step {i}/4 — `{stage}.py`** (GPT)…\n"
            )
            code = await self._llm_generate_stage(spec, stage, artifacts={})
            if not code:
                return self._fail(state, "generate_all_code", f"Empty code for stage: {stage}")

            path = f"{CODE_DIR}/{stage}.py"
            await self._write_file(path, code)
            generated_code[stage] = code
            log.info("execution.codegen.written", stage=stage, code_chars=len(code))

            preview = "\n".join(code.splitlines()[:50])
            await self.session.send_stream(
                self.name,
                f"```python\n{preview}\n{'…' if len(code.splitlines()) > 50 else ''}\n```\n\n",
            )

        # ── Build shell script ────────────────────────────────────────────────
        run_script = _build_run_script(workspace, retrieval_cmd_raw)
        await self._write_file(f"{CODE_DIR}/run_all.sh", run_script)
        log.info("execution.codegen.script_written", chars=len(run_script))

        await self.session.send_stream(
            self.name,
            f"---\n\n**Shell script** saved to `{CODE_DIR}/run_all.sh`:\n"
            f"```bash\n{run_script}\n```\n\n",
        )
        merged: ExecutionState = {
            **state,
            "generated_code": generated_code,
            "retrieval_cmd": retrieval_cmd_raw,
            "run_script": run_script,
            "stage_progress": state.get("stage_progress") or _fresh_stage_progress(),
        }
        await self._persist_execution_progress_from_state(merged)
        return {
            "generated_code": generated_code,
            "retrieval_cmd": retrieval_cmd_raw,
            "run_script": run_script,
        }

    async def _n_ask_approval(self, state: ExecutionState) -> dict:
        """Ask the user to confirm execution after showing the generated shell script."""
        log.info("execution.approval.asked")
        run_script = state.get("run_script") or "(no script — see experiment/)"
        question = (
            "All code has been generated. Here is the script that will run:\n\n"
            f"```bash\n{run_script}\n```\n\n"
            "This will write files and run shell commands in your workspace.\n"
            "Reply **`yes`** to execute autonomously, or **`no`** to abort."
        )
        await self.session.send_action(
            self.name, "ask_user", {"question": question, "kind": "free"}
        )
        answer = await self.session.wait_user_answer(timeout=1800)
        answer_norm = (answer or "").strip().lower()
        approved = answer_norm in {"y", "yes", "ok", "go", "run", "approve", "auto"}
        log.info(
            "execution.approval.answered",
            approved=approved,
            answer_preview=(answer or "")[:40],
        )
        await self.session.send_stream(
            self.name, f"{'APPROVED — starting execution.' if approved else 'ABORTED — no code was executed.'}\n"
        )
        return {"approved": approved, "approval_answer": answer}

    async def _n_retrieval(self, state: ExecutionState) -> dict:
        """Execute the pre-generated retrieval command."""
        log.info("execution.node.start", node="retrieval")
        cmd = state.get("retrieval_cmd") or ""
        if not cmd:
            return self._fail(state, "retrieval", "No retrieval command was generated.")
        up_run = await self._mark_execution_stage(state, "retrieval", "running")
        state = {**state, **up_run}
        await self.session.send_stream(self.name, f"\n### Retrieval\n`$ {cmd}`\n")
        result = await self._bash(cmd)
        exit_code = result.get("exit_code", 0)
        stdout_tail = _tail(result.get("stdout", ""), 800)
        stderr_tail = _tail(result.get("stderr", ""), 400)
        log.info(
            "execution.retrieval.done",
            exit_code=exit_code,
            stdout_chars=len(result.get("stdout", "")),
            stderr_chars=len(result.get("stderr", "")),
        )
        if stdout_tail:
            await self.session.send_stream(self.name, f"```\n{stdout_tail}\n```\n")
        if exit_code != 0:
            await self.session.send_stream(
                self.name, f"Retrieval exited {exit_code}. stderr:\n```\n{stderr_tail}\n```\n"
            )
            up_fail = await self._mark_execution_stage(
                state,
                "retrieval",
                "failed",
                exit_code=exit_code,
                error_summary=stderr_tail[:200],
            )
            return {
                **self._fail(
                    state,
                    "retrieval",
                    f"Retrieval exited {exit_code}: {stderr_tail[:400]}",
                ),
                **up_fail,
            }
        await self.session.send_stream(self.name, f"Retrieval done (exit 0).\n")
        up_done = await self._mark_execution_stage(state, "retrieval", "done", exit_code=0)
        return {**self._record_artifact(state, "retrieval", cmd, result), **up_done}

    async def _n_execute_process_data(self, state: ExecutionState) -> dict:
        return await self._execute_stage(state, "process_data")

    async def _n_execute_train(self, state: ExecutionState) -> dict:
        return await self._execute_stage(state, "train")

    async def _n_execute_evaluate(self, state: ExecutionState) -> dict:
        return await self._execute_stage(state, "evaluate")

    async def _n_report(self, state: ExecutionState) -> dict:
        log.info(
            "execution.node.start",
            node="report",
            artifact_count=len(state.get("artifacts") or {}),
            error_count=len(state.get("errors") or []),
        )
        try:
            await self._write_file(
                PROGRESS_FILE, json.dumps({"overall_status": "done"}, indent=2)
            )
            for st in self.STAGES_WITH_CODE:
                await self._write_file(
                    f".noteweave/debug_{st}.json",
                    json.dumps({"status": "cleared", "stage": st}),
                )
        except Exception as exc:
            log.warning("execution.progress.cleanup_failed", error=repr(exc))
        spec = state.get("spec", {})
        artifacts = state.get("artifacts", {})
        errors = state.get("errors", [])
        discarded = state.get("discarded", {}) or {}
        discarded_block = (
            "\n".join(f"- {name}: {reason}" for name, reason in discarded.items())
            or "(none)"
        )
        results_files_block = await self._read_experiment_results_block()
        await self.session.send_stream(
            self.name,
            "\n## On-disk result files (experiment/)\n\n" + results_files_block + "\n\n",
        )
        user = REPORT_USER_TEMPLATE.format(
            spec_json=json.dumps(spec, indent=2),
            discarded_block=discarded_block,
            results_files_block=results_files_block,
            artifacts_block=_fmt_artifacts_block(artifacts),
            errors_block="\n".join(f"- {e}" for e in errors) or "(none)",
        )
        try:
            text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.3).complete(
                system=REPORT_SYSTEM, user=user, label="execution.report",
            )
        except Exception as exc:
            log.exception("execution.report.llm_failed", error=repr(exc))
            text = "# Execution report\n\n(could not generate summary — see artifacts)\n"
        await self._write_file(".noteweave/context_execution.md", text)
        await self.session.send_stream(self.name, f"\n{text}\n")
        log.info("execution.report.done", chars=len(text))
        return {}

    # ── stage runner (generate + fix-on-error loop) ──────────────────────────

    async def _llm_retrieval_cmd(self, state: ExecutionState) -> str | None:
        """Ask GPT for the bash retrieval command. Returns the command string or None on error."""
        spec = state.get("spec", {})
        user = RETRIEVAL_USER_TEMPLATE.format(
            task=spec.get("task", state.get("task", "")),
            data_source=spec.get("data_source") or "(unspecified)",
            data_url=spec.get("data_url") or "(unspecified)",
            gaps=", ".join(spec.get("gaps", [])) or "(none)",
        )
        try:
            text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                system=RETRIEVAL_SYSTEM.format(workspace=state["workspace"], data_dir=DATA_DIR),
                user=user,
                label="execution.retrieval",
            )
        except Exception as exc:
            log.error("execution.retrieval.llm_failed", error=repr(exc))
            return None

        cmd = _strip_fences(text).strip()
        if not cmd:
            log.warning("execution.retrieval.empty_cmd")
            return None
        if "cd " not in cmd.split("&&", 1)[0]:
            cmd = _wrap_cd(cmd, state["workspace"])
        ok, reason = _is_safe_bash(cmd)
        if not ok:
            log.warning("execution.retrieval.unsafe", reason=reason, cmd_preview=cmd[:160])
            return None
        log.info("execution.retrieval.cmd_generated", cmd_chars=len(cmd), cmd_preview=cmd[:200])
        return cmd

    async def _llm_generate_stage(self, spec: dict, stage: str, artifacts: dict) -> str:
        """Ask GPT to generate code for a stage. Returns code string (may be empty on error)."""
        user = STAGE_USER_TEMPLATE.format(
            stage=stage,
            code_dir=CODE_DIR,
            data_dir=DATA_DIR,
            sys_info_block="(hardware info not available — use torch.cuda.is_available() for device selection)",
            spec_json=json.dumps(spec, indent=2),
            instructions_block="(no explore-phase plan available)",
            artifacts_block=_fmt_artifacts_block(artifacts),
        )
        t0 = time.monotonic()
        try:
            text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                system=STAGE_SYSTEM.format(
                    code_dir=CODE_DIR, data_dir=DATA_DIR,
                    sys_info_block="(hardware info not available — use torch.cuda.is_available() for device selection)",
                ),
                user=user,
                label="execution.code_stage",
            )
        except Exception as exc:
            log.error("execution.stage.llm_failed", stage=stage, error=repr(exc))
            return ""
        code = _strip_fences(text)
        log.info(
            "execution.stage.generated",
            stage=stage,
            code_chars=len(code),
            llm_ms=int((time.monotonic() - t0) * 1000),
        )
        return code

    async def _verify_stage_artifacts(
        self, stage: str, spec: dict
    ) -> tuple[bool, str]:
        """Check the result JSON(s) the stage was supposed to write.

        Returns (True, "") when the on-disk files match the schema required by
        STAGE_SYSTEM, otherwise (False, reason) describing what's missing. The
        reason is fed to DebugLoop so the patcher knows exactly what to fix.
        """
        stage_path = f"{CODE_DIR}/results_{stage}.json"
        raw = await self._read_file(stage_path, limit=24000)
        if not raw or raw.startswith("(file"):
            return False, f"`{stage_path}` was not written by the stage."
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return False, f"`{stage_path}` is not valid JSON: {exc}"
        if not isinstance(data, dict):
            return False, f"`{stage_path}` must be a JSON object (got {type(data).__name__})."

        missing = [k for k in ARTIFACT_REQUIRED_KEYS if k not in data]
        if missing:
            return False, (
                f"`{stage_path}` is missing required keys {missing}. "
                f"Current contents: {raw.strip()[:300]}"
            )
        metrics = data.get("metrics")
        if not isinstance(metrics, dict):
            return False, (
                f"`{stage_path}` field `metrics` must be an object, "
                f"got {type(metrics).__name__}."
            )
        if stage in ARTIFACT_NUMERIC_STAGES:
            has_numeric = any(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                for v in metrics.values()
            )
            if not has_numeric:
                return False, (
                    f"`{stage_path}` field `metrics` has no numeric values. "
                    f"Current: {json.dumps(metrics)[:300]}. "
                    f"Stage `{stage}` must report at least one numeric score."
                )

        if stage == "evaluate":
            canon_path = f"{CODE_DIR}/results.json"
            raw2 = await self._read_file(canon_path, limit=24000)
            if not raw2 or raw2.startswith("(file"):
                return False, (
                    f"`{canon_path}` was not written by the evaluate stage "
                    "(required canonical run summary)."
                )
            try:
                data2 = json.loads(raw2)
            except json.JSONDecodeError as exc:
                return False, f"`{canon_path}` is not valid JSON: {exc}"
            if not isinstance(data2, dict):
                return False, f"`{canon_path}` must be a JSON object."
            has_numeric = any(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                for v in data2.values()
            )
            if not has_numeric:
                metric_name = (spec.get("metric") or "").strip() or "the primary metric"
                return False, (
                    f"`{canon_path}` has no numeric metric values. "
                    f"It must include a numeric value for {metric_name!r} and `metric_name`. "
                    f"Current contents: {raw2.strip()[:300]}"
                )

        return True, ""

    async def _execute_stage(self, state: ExecutionState, stage: str) -> dict:
        """Run the already-written stage file; on failure hand off to DebugLoop.

        After a successful (exit 0) run, verify the stage wrote its
        `results_<stage>.json` (plus `results.json` for evaluate) matching the
        schema STAGE_SYSTEM demands. If verification fails, re-invoke DebugLoop
        with a synthesised ArtifactVerificationError so the patcher fills in
        the missing metric fields.
        """
        log.info("execution.node.start", node=f"execute_{stage}")
        path = f"{CODE_DIR}/{stage}.py"
        cmd = _wrap_cd(f"python {path}", state["workspace"])

        ok, reason = _is_safe_bash(cmd)
        if not ok:
            log.warning("execution.stage.unsafe", stage=stage, reason=reason)
            up = await self._mark_execution_stage(state, stage, "failed", error_summary=reason)
            return {**self._fail(state, stage, reason), **up}

        up_run = await self._mark_execution_stage(state, stage, "running")
        state = {**state, **up_run}

        await self.session.send_stream(self.name, f"\n### Running `{stage}`\n`$ python {path}`\n")
        log.info("execution.stage.run", stage=stage, attempt=0)
        result = await self._bash(cmd)

        code = state.get("generated_code", {}).get(stage, "")

        if result.get("exit_code", 0) != 0:
            await self.session.send_stream(
                self.name,
                f"`{stage}` failed (exit {result.get('exit_code')}). Starting interactive debug…\n",
            )
            dbg = DebugLoop(
                self.session,
                stage,
                code,
                path,
                cmd,
                state["workspace"],
            )
            dbg_result = await dbg.run(
                result.get("stdout", ""),
                result.get("stderr", ""),
                result.get("exit_code", 1),
            )
            code = dbg_result.final_code
            cmd = dbg_result.final_cmd
            result = dbg_result.bash_result

        # Artifact-schema verification — runs only when the stage exited 0.
        # A stage can exit 0 yet emit `{"success": true}` (or nothing) to the
        # result JSON, so the schema check is what makes metrics reliable.
        artifact_reason = ""
        artifacts_valid = True
        if result.get("exit_code", 0) == 0:
            artifacts_valid = False
            for cycle in range(ARTIFACT_VERIFY_MAX_CYCLES):
                ok_art, artifact_reason = await self._verify_stage_artifacts(
                    stage, state.get("spec") or {}
                )
                if ok_art:
                    artifact_reason = ""
                    artifacts_valid = True
                    break
                log.warning(
                    "execution.stage.artifact_check_failed",
                    stage=stage,
                    cycle=cycle + 1,
                    reason=artifact_reason[:300],
                )
                await self.session.send_stream(
                    self.name,
                    f"`{stage}` exited 0 but artifact check failed "
                    f"(cycle {cycle + 1}/{ARTIFACT_VERIFY_MAX_CYCLES}):\n"
                    f"> {artifact_reason}\n"
                    f"Re-invoking debug loop to patch the stage.\n",
                )

                # Re-read from disk so we patch the latest version (the first
                # run or a prior debug cycle may have rewritten the file).
                disk_code = await self._read_file(path, limit=60000)
                if disk_code and not disk_code.startswith("(file"):
                    code = disk_code

                synthetic_stderr = _artifact_failure_stderr(
                    stage, artifact_reason, state.get("spec") or {}
                )
                dbg = DebugLoop(
                    self.session, stage, code, path, cmd, state["workspace"],
                )
                dbg_result = await dbg.run(
                    result.get("stdout", ""), synthetic_stderr, 2
                )
                code = dbg_result.final_code
                cmd = dbg_result.final_cmd
                result = dbg_result.bash_result
                if not dbg_result.resolved:
                    # User aborted or max turns hit — stop looping; fall through
                    # to the normal exit-code-based branch below.
                    break
            if not artifacts_valid:
                # Revalidate after the debug loop: the last patch attempt may
                # have fixed the artifacts without a passing check (e.g. the
                # loop was aborted before re-verifying).
                ok_art, artifact_reason = await self._verify_stage_artifacts(
                    stage, state.get("spec") or {}
                )
                artifacts_valid = ok_art
                if ok_art:
                    artifact_reason = ""
                else:
                    log.warning(
                        "execution.stage.artifact_check_exhausted",
                        stage=stage,
                        reason=artifact_reason[:300],
                    )
                    await self.session.send_stream(
                        self.name,
                        f"Artifact check for `{stage}` still failing after "
                        f"patch attempts — marking stage failed.\n"
                        f"> {artifact_reason[:300]}\n",
                    )

        exit_code = result.get("exit_code", 0)
        stdout_out = _tail(result.get("stdout", ""), 1000)
        stderr_out = _tail(result.get("stderr", ""), 500)

        if stdout_out:
            await self.session.send_stream(self.name, f"```\n{stdout_out}\n```\n")

        if exit_code != 0 or not artifacts_valid:
            if exit_code != 0:
                fail_msg = f"{stage} failed after debug loop: {stderr_out[:400]}"
                fail_summary = stderr_out[:200]
                await self.session.send_stream(
                    self.name,
                    f"`{stage}` failed (exit {exit_code}):\n```\n{stderr_out}\n```\n",
                )
            else:
                fail_msg = (
                    f"{stage} failed: required artifacts invalid or missing: "
                    f"{artifact_reason[:400]}"
                )
                fail_summary = f"artifacts incomplete: {artifact_reason[:180]}"
                await self.session.send_stream(
                    self.name,
                    f"`{stage}` failed: required artifacts invalid or missing.\n"
                    f"> {artifact_reason[:400]}\n",
                )
            log.error(
                "execution.stage.failed",
                stage=stage,
                exit_code=exit_code,
                stderr_tail=stderr_out[:400],
                artifact_reason=artifact_reason[:300],
            )
            up_fail = await self._mark_execution_stage(
                state,
                stage,
                "failed",
                exit_code=exit_code,
                error_summary=fail_summary,
            )
            return {
                **self._fail(state, stage, fail_msg),
                **up_fail,
            }

        log.info(
            "execution.stage.done",
            stage=stage,
            exit_code=exit_code,
            stdout_chars=len(result.get("stdout", "")),
            stderr_chars=len(result.get("stderr", "")),
        )
        done_note = ""
        await self.session.send_stream(self.name, f"`{stage}` finished successfully.\n")
        up_done = await self._mark_execution_stage(
            state, stage, "done", exit_code=0, error_summary=done_note
        )
        gen = dict(state.get("generated_code") or {})
        gen[stage] = code
        return {
            **self._record_artifact(state, stage, path, result),
            **up_done,
            "generated_code": gen,
        }

    # ── state update helpers ─────────────────────────────────────────────────

    def _fail(self, state: ExecutionState, stage: str, msg: str) -> dict:
        return {
            "errors": list(state.get("errors", [])) + [f"{stage}: {msg}"],
            "fatal": True,
        }

    def _record_artifact(
        self, state: ExecutionState, stage: str, source: str, bash_result: dict
    ) -> dict:
        artifacts = dict(state.get("artifacts", {}))
        artifacts[stage] = {
            "source": source,
            "exit_code": bash_result.get("exit_code", 0),
            "stdout_tail": _tail(bash_result.get("stdout", ""), 1500),
            "stderr_tail": _tail(bash_result.get("stderr", ""), 1500),
        }
        return {"artifacts": artifacts}

    # ── thin wrappers over session client-side tools ─────────────────────────

    async def _read_experiment_results_block(self) -> str:
        """Load JSON written by stages so the report LLM sees metrics even if bash tails are empty."""
        paths = [
            f"{CODE_DIR}/results.json",
            f"{CODE_DIR}/results_evaluate.json",
            f"{CODE_DIR}/results_train.json",
            f"{CODE_DIR}/results_process_data.json",
        ]
        parts: list[str] = []
        for p in paths:
            raw = await self._read_file(p, limit=24000)
            if not raw:
                continue
            if raw.startswith("(file"):
                continue
            snippet = raw.strip()
            if len(snippet) > 12000:
                snippet = snippet[:12000] + "\n…(truncated)"
            parts.append(f"### {p}\n```json\n{snippet}\n```")
        if not parts:
            return (
                f"(No result JSON files found under `{CODE_DIR}/`. "
                f"The evaluate stage must write `{CODE_DIR}/results.json`; "
                f"each stage must write `{CODE_DIR}/results_<stage>.json`.)"
            )
        return "\n\n".join(parts)

    async def _list_files(self, path: str) -> str:
        t0 = time.monotonic()
        await self.session.send_action(self.name, "list_files", {"path": path})
        out = await self.session.wait_observation("list_files", timeout=30)
        log.debug(
            "execution.tool.list_files",
            path=path,
            chars=len(out or ""),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return out

    async def _read_file(self, path: str, limit: int = 8000) -> str:
        t0 = time.monotonic()
        await self.session.send_action(
            self.name, "read_file", {"path": path, "offset": 0, "limit": limit}
        )
        out = await self.session.wait_observation("read_file", timeout=30)
        log.debug(
            "execution.tool.read_file",
            path=path,
            chars=len(out or ""),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return out

    async def _write_file(self, path: str, content: str) -> str:
        t0 = time.monotonic()
        await self.session.send_action(
            self.name, "write_file", {"path": path, "content": content}
        )
        out = await self.session.wait_observation("write_file", timeout=60)
        log.info(
            "execution.tool.write_file",
            path=path,
            chars=len(content or ""),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return out

    async def _bash(self, command: str) -> dict:
        t0 = time.monotonic()
        await self.session.send_action(
            self.name, "bash", {"command": command, "cwd": self.session.workspace_path or "."}
        )
        raw = await self.session.wait_observation("bash", timeout=self.BASH_TIMEOUT_S)
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"stdout": raw or "", "stderr": "", "exit_code": 0}
        log.info(
            "execution.tool.bash",
            cmd_preview=command[:180],
            exit_code=parsed.get("exit_code", 0),
            stdout_chars=len(parsed.get("stdout", "")),
            stderr_chars=len(parsed.get("stderr", "")),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return parsed


# ── formatting helpers ──────────────────────────────────────────────────────

def _fmt_artifacts_block(artifacts: dict) -> str:
    if not artifacts:
        return "(none yet)"
    lines: list[str] = []
    for name, data in artifacts.items():
        if isinstance(data, dict):
            lines.append(
                f"- {name} (exit={data.get('exit_code')}, source={data.get('source')}):\n"
                f"  stdout_tail: {data.get('stdout_tail', '')[:500]}\n"
                f"  stderr_tail: {data.get('stderr_tail', '')[:500]}"
            )
        else:
            lines.append(f"- {name}: {str(data)[:400]}")
    return "\n".join(lines)


def _artifact_failure_stderr(stage: str, reason: str, spec: dict) -> str:
    """Synthesise a stderr body for DebugLoop when a stage ran 0 but produced bad JSON."""
    metric_name = (spec.get("metric") or "").strip() or "the primary metric"
    lines = [
        f"ArtifactVerificationError: stage `{stage}` exited 0 but did not produce the required result files.",
        "",
        f"Reason: {reason}",
        "",
        "Required schema (from STAGE_SYSTEM prompt):",
        f"- `{CODE_DIR}/results_{stage}.json` must be a JSON object with keys:",
        "    `stage` (string), `status` ('ok' or 'error'),",
        "    `metrics` (object of numeric scores), `notes` (string).",
    ]
    if stage in ARTIFACT_NUMERIC_STAGES:
        lines.append("- `metrics` must contain at least one numeric score (e.g. loss, accuracy).")
    if stage == "evaluate":
        lines += [
            f"- `{CODE_DIR}/results.json` MUST ALSO be written with:",
            f"    the numeric primary metric ({metric_name}) and `metric_name`,",
            "    plus `epochs` (if known) and `figures` (list of paths, if any).",
        ]
    lines += [
        "",
        "The script ran to completion but the on-disk JSON is missing required fields or values.",
        "Patch the Python so the metrics already computed during the run are serialised into",
        "the result files using the full schema above — do not change the training/evaluation logic.",
    ]
    return "\n".join(lines)


def _default_flow() -> str:
    return (
        "flowchart TD\n"
        "    A([plan.md]) --> B[retrieval]\n"
        "    B --> C[process_data]\n"
        "    C --> D[train]\n"
        "    D --> E[evaluate]\n"
        "    E --> F([report])\n"
    )
