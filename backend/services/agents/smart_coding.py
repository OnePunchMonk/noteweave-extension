"""
agents/smart_coding.py — SmartCodingAgent.

Bridges:
  CodingAgent     — ReACT loop, env persistence, experiment selection
  ExecutionAgent  — context loading, structured planning, artifact verification
  OpenClaudeAgent — multi-phase preamble, all .noteweave/*.md loaded

Flow in run():
  0. Load all .noteweave/*.md via session tools (plan.md first)
  1. LLM-filter context (ContextFilterDecision)
  2. Check env (context_coding.md) or ask user to set up / choose env
  3. Structured planning (ExecutionSpec + Mermaid chart)
  4. Generate all stage scripts upfront
  5. Approval gate — show shell script, ask yes/no
  6. Build enriched task and enter native Anthropic ReACT loop
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime

from pydantic import BaseModel, Field

from core.logger import get_logger
from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.smart_coding import SMART_CODING_STATIC
from services.agents.prompts.execution import (
    CONTEXT_FILTER_SYSTEM,
    CONTEXT_FILTER_USER_TEMPLATE,
    PLANNER_SYSTEM,
    PLANNER_USER_TEMPLATE,
    STAGE_SYSTEM,
    STAGE_USER_TEMPLATE,
    RETRIEVAL_SYSTEM,
    RETRIEVAL_USER_TEMPLATE,
)
from services.agents.types import Tool
from services.tools.common import ask_user_tool
from utils.llm_utils import llm_structured, llm_response

log = get_logger(__name__)

CODE_DIR = "experiment"
DATA_DIR = "data"
BASH_TIMEOUT_S = 300
_MAX_MD_FILE_CHARS = 4000
_MAX_MD_TOTAL_CHARS = 16000

ARTIFACT_REQUIRED_KEYS = ("stage", "status", "metrics", "notes")
ARTIFACT_NUMERIC_STAGES = ("train", "evaluate")
STAGES_WITH_CODE = ("process_data", "train", "evaluate")


# ── Pydantic models (defined locally to avoid importing ExecutionAgent) ───────


class ContextFilterDecision(BaseModel):
    keep_files: list[str] = Field(default_factory=list)
    discard_reasons: dict[str, str] = Field(default_factory=dict)
    needs_user_confirm: bool = False


class ExecutionSpec(BaseModel):
    task: str = Field(default="")
    data_source: str = Field(default="")
    data_url: str = Field(default="")
    preprocess: str = Field(default="")
    model: str = Field(default="")
    metric: str = Field(default="")
    training: str = Field(default="")
    flow: str = Field(default="")
    gaps: list[str] = Field(default_factory=list)


# ── The agent ─────────────────────────────────────────────────────────────────


class SmartCodingAgent(ReACTAgent):
    name = "smart_coding"
    max_iterations = 60
    static_prompt = SMART_CODING_STATIC
    llm_provider = "anthropic"
    enable_bash = True
    enable_read_file = True
    enable_write_file = True
    # Compact every 8 iterations; keep last 16 messages (~8 turns)
    compaction_interval = 8
    compaction_window = 16
    # Truncate observations inside the kept window aggressively
    compaction_obs_limit = 800

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(self._make_verify_tool())

    # ── tool factory ──────────────────────────────────────────────────────────

    def _make_verify_tool(self) -> Tool:
        agent_self = self

        async def _verify(session, stage: str = "") -> str:
            stage_path = f"{CODE_DIR}/results_{stage}.json"
            await session.send_action(
                agent_self.name, "read_file",
                {"path": stage_path, "offset": 0, "limit": 24000},
            )
            raw = await session.wait_observation("read_file", timeout=30)
            if not raw or raw.startswith("(file"):
                return f"FAIL: `{stage_path}` was not written by the stage."
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                return f"FAIL: `{stage_path}` is not valid JSON: {exc}"
            if not isinstance(data, dict):
                return f"FAIL: `{stage_path}` must be a JSON object."
            missing = [k for k in ARTIFACT_REQUIRED_KEYS if k not in data]
            if missing:
                return (
                    f"FAIL: `{stage_path}` missing required keys {missing}. "
                    f"Current contents: {raw.strip()[:300]}"
                )
            metrics = data.get("metrics")
            if not isinstance(metrics, dict):
                return f"FAIL: `{stage_path}` field `metrics` must be an object."
            if stage in ARTIFACT_NUMERIC_STAGES:
                has_numeric = any(
                    isinstance(v, (int, float)) and not isinstance(v, bool)
                    for v in metrics.values()
                )
                if not has_numeric:
                    return (
                        f"FAIL: `{stage_path}` `metrics` has no numeric values. "
                        f"Current: {json.dumps(metrics)[:300]}"
                    )
            if stage == "evaluate":
                canon = f"{CODE_DIR}/results.json"
                await session.send_action(
                    agent_self.name, "read_file",
                    {"path": canon, "offset": 0, "limit": 24000},
                )
                raw2 = await session.wait_observation("read_file", timeout=30)
                if not raw2 or raw2.startswith("(file"):
                    return f"FAIL: `{canon}` was not written by the evaluate stage."
                try:
                    data2 = json.loads(raw2)
                except json.JSONDecodeError as exc:
                    return f"FAIL: `{canon}` is not valid JSON: {exc}"
                if not isinstance(data2, dict):
                    return f"FAIL: `{canon}` must be a JSON object."
                if not any(
                    isinstance(v, (int, float)) and not isinstance(v, bool)
                    for v in data2.values()
                ):
                    return (
                        f"FAIL: `{canon}` has no numeric metric values. "
                        f"Contents: {raw2.strip()[:300]}"
                    )
            return "ok"

        return Tool(
            name="verify_stage_artifacts",
            description=(
                "Verify that a stage wrote its required results JSON artifact. "
                "Call after each stage exits 0. Returns 'ok' or a FAIL reason."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "stage": {
                        "type": "string",
                        "description": "Stage name: retrieval, process_data, train, or evaluate",
                    },
                },
                "required": ["stage"],
            },
            execute=_verify,
        )

    # ── session helpers ───────────────────────────────────────────────────────

    async def _list_files_raw(self, path: str) -> str:
        await self.session.send_action(self.name, "list_files", {"path": path})
        return await self.session.wait_observation("list_files", timeout=30) or ""

    async def _read_file_raw(self, path: str, limit: int = 8000) -> str:
        await self.session.send_action(
            self.name, "read_file", {"path": path, "offset": 0, "limit": limit}
        )
        return await self.session.wait_observation("read_file", timeout=30) or ""

    async def _write_file_raw(self, path: str, content: str) -> None:
        await self.session.send_action(
            self.name, "write_file", {"path": path, "content": content}
        )
        await self.session.wait_observation("write_file", timeout=60)

    async def _bash_raw(self, command: str) -> dict:
        await self.session.send_action(
            self.name, "bash",
            {"command": command, "cwd": self.session.workspace_path or "."},
        )
        raw = await self.session.wait_observation("bash", timeout=BASH_TIMEOUT_S) or ""
        try:
            return json.loads(raw)
        except Exception:
            return {"stdout": raw, "stderr": "", "exit_code": 0}

    # ── pre-phase 0: load all .noteweave/*.md ─────────────────────────────────

    async def _load_all_noteweave_context(self) -> tuple[dict[str, str], str]:
        names_raw = await self._list_files_raw(".noteweave")
        if not names_raw:
            return {}, ""

        md_names = sorted(n for n in names_raw.splitlines() if n.endswith(".md"))
        if "plan.md" in md_names:
            md_names = ["plan.md"] + [n for n in md_names if n != "plan.md"]

        files: dict[str, str] = {}
        total = 0
        for name in md_names:
            # instructions.md is the core experimental plan from /explore — give it 2× budget
            file_char_limit = _MAX_MD_FILE_CHARS * 2 if name == "instructions.md" else _MAX_MD_FILE_CHARS
            content = await self._read_file_raw(
                f".noteweave/{name}", limit=file_char_limit + 200
            )
            if not content or content.startswith("(file"):
                continue
            if name == "context_execution.md":
                for marker in ("## openclaude stdout (tail)", "## stderr tail"):
                    idx = content.find(marker)
                    if idx != -1:
                        content = content[:idx].rstrip()
            if not content.strip():
                continue
            if len(content) > file_char_limit:
                content = content[:file_char_limit] + "\n…(truncated)"
            if total + len(content) > _MAX_MD_TOTAL_CHARS:
                break
            files[name] = content
            total += len(content)

        return files, files.get("plan.md", "")

    # ── pre-phase 1: LLM context filter ──────────────────────────────────────

    async def _filter_context(
        self, task: str, candidates: dict[str, str]
    ) -> dict[str, str]:
        if len(candidates) <= 1:
            return candidates

        previews_block = "\n\n".join(
            f"### {name}\n{(content or '')[:400]}"
            for name, content in candidates.items()
        )
        user_prompt = CONTEXT_FILTER_USER_TEMPLATE.format(
            task=task or "(empty task)",
            previews_block=previews_block,
        )
        try:
            decision, _ = await llm_structured(
                prompt=user_prompt,
                response_model=ContextFilterDecision,
                system=CONTEXT_FILTER_SYSTEM,
                temperature=0.1,
            )
        except Exception as exc:
            log.warning("smart_coding.context.filter_failed", error=repr(exc))
            await self.session.send_stream(
                self.name, "Context filter unavailable — keeping all files.\n"
            )
            return candidates

        candidate_set = set(candidates.keys())
        proposed_keep = [f for f in decision.keep_files if f in candidate_set]
        proposed_drop = sorted(candidate_set - set(proposed_keep))

        if not proposed_drop:
            await self.session.send_stream(
                self.name,
                f"Context: keeping all {len(candidate_set)} file(s).\n",
            )
            return candidates

        keep_lines = "\n".join(f"- {f}" for f in proposed_keep) or "- (none)"
        drop_lines = "\n".join(
            f"- {f}: {decision.discard_reasons.get(f, 'not relevant')}"
            for f in proposed_drop
        )
        question = (
            "Some `.noteweave/*.md` files look unrelated to this task.\n\n"
            f"Proposed to **KEEP**:\n{keep_lines}\n\n"
            f"Proposed to **DROP**:\n{drop_lines}\n\n"
            "Reply `yes` to accept, `all` to keep everything, or a comma-separated "
            "list of filenames to keep."
        )
        await self.session.send_action(
            self.name, "ask_user", {"question": question, "kind": "free"}
        )
        reply = (
            await self.session.wait_user_answer(timeout=900) or ""
        ).strip().lower()

        if reply in {"yes", "y", "ok", "", "accept"}:
            final_keep = set(proposed_keep)
        elif reply == "all":
            final_keep = candidate_set
        elif "," in reply or reply in {n.lower() for n in candidates}:
            requested = {p.strip() for p in reply.split(",") if p.strip()}
            name_by_lower = {n.lower(): n for n in candidates}
            final_keep = {
                name_by_lower[p.lower()]
                for p in requested
                if p.lower() in name_by_lower
            }
        else:
            final_keep = set(proposed_keep)

        dropped = sorted(candidate_set - final_keep)
        await self.session.send_stream(
            self.name,
            f"Context: keeping {sorted(final_keep) or 'nothing'}; "
            f"dropping {dropped or 'nothing'}.\n",
        )
        return {k: v for k, v in candidates.items() if k in final_keep}

    # ── pre-phase 2a: load existing env ──────────────────────────────────────

    async def _load_env_from_context(self) -> dict:
        try:
            content = await self._read_file_raw(
                ".noteweave/context_coding.md", limit=4000
            )
            if content and not content.startswith("(file"):
                match = re.search(r'```json\s*(\{.*?\})\s*```', content, re.DOTALL)
                if match:
                    data = json.loads(match.group(1))
                    if data.get("env_ready"):
                        return data
        except Exception:
            pass
        return {}

    # ── pre-phase 2b: interactive env setup ──────────────────────────────────

    async def _setup_env_interactive(self) -> dict:
        await self.session.send_stream(
            self.name,
            "**No Python environment found.**\n\n"
            "Choose:\n"
            "- **(a)** Create a new `.venv` in your workspace\n"
            "- **(b)** Enter the path to an existing venv or conda env\n"
            "- **(c)** Use system python\n\n",
        )
        await self.session.send_action(
            self.name, "ask_user",
            {
                "question": (
                    "Python env: (a) create new .venv, "
                    "(b) path to existing env, or (c) system python?"
                )
            },
        )
        reply = (await self.session.wait_user_answer(timeout=300) or "").strip()
        reply_lower = reply.lower()
        workspace = (self.session.workspace_path or ".").strip() or "."

        if reply_lower in {"a", "create", "new"} or reply_lower.startswith("a "):
            venv_path = f"{workspace}/.venv"
            await self.session.send_stream(
                self.name, f"Creating venv at `{venv_path}`…\n"
            )
            result = await self._bash_raw(f"python3 -m venv {venv_path}")
            if result.get("exit_code", 0) != 0:
                err = (result.get("stderr") or result.get("stdout") or "")[:400]
                await self.session.send_stream(
                    self.name,
                    f"Venv creation failed: `{err}`\n\n"
                    "Please enter the path to an existing venv or conda environment:\n",
                )
                await self.session.send_action(
                    self.name, "ask_user", {"question": "Path to venv/conda env:"}
                )
                venv_path = (
                    await self.session.wait_user_answer(timeout=300) or ""
                ).strip()
        elif reply_lower in {"c", "system"} or "system" in reply_lower:
            result = await self._bash_raw(
                "which python3 2>/dev/null || which python 2>/dev/null || echo python"
            )
            python_path = (
                (result.get("stdout") or "python").strip().splitlines() or ["python"]
            )[0]
            env: dict = {
                "env_ready": True,
                "venv_path": "",
                "python_path": python_path,
                "package_manager": "pip",
                "gpu_info": "unknown",
                "cuda_version": "unknown",
            }
            await self._persist_env(env)
            await self.session.send_stream(
                self.name, f"Using system python: `{python_path}`\n"
            )
            return env
        else:
            venv_path = reply.strip() or f"{workspace}/.venv"

        # Validate venv_path
        python_path = f"{venv_path}/bin/python"
        result = await self._bash_raw(f'"{python_path}" --version 2>&1')
        if result.get("exit_code", 0) != 0:
            python_path_win = f"{venv_path}/Scripts/python"
            result2 = await self._bash_raw(f'"{python_path_win}" --version 2>&1')
            if result2.get("exit_code", 0) == 0:
                python_path = python_path_win
            else:
                err_msg = (
                    result.get("stdout") or result.get("stderr") or ""
                )[:300]
                await self.session.send_stream(
                    self.name,
                    f"Could not find Python at `{python_path}`: `{err_msg}`\n"
                    "Please enter the correct path to your venv/conda env:\n",
                )
                await self.session.send_action(
                    self.name,
                    "ask_user",
                    {"question": "Full path to venv/conda env:"},
                )
                venv_path = (
                    await self.session.wait_user_answer(timeout=300) or ""
                ).strip()
                python_path = f"{venv_path}/bin/python"

        env = {
            "env_ready": True,
            "venv_path": venv_path,
            "python_path": python_path,
            "package_manager": "pip",
            "gpu_info": "unknown",
            "cuda_version": "unknown",
        }
        await self._persist_env(env)
        await self.session.send_stream(
            self.name, f"Environment ready: `{python_path}`\n"
        )
        return env

    async def _persist_env(self, env: dict) -> None:
        summary = json.dumps(env, indent=2, default=str)[:3000]
        content = (
            f"<!-- Updated: {datetime.now().isoformat()} -->\n"
            f"## Coding Agent Context\n\n```json\n{summary}\n```"
        )
        try:
            await self._write_file_raw(".noteweave/context_coding.md", content)
        except Exception:
            pass

    # ── pre-phase 2c: check for existing generated files ─────────────────────

    async def _check_existing_code(self) -> dict[str, dict]:
        """Return per-stage status: exists, complete (non-trivial content), size."""
        results: dict[str, dict] = {}
        for stage in STAGES_WITH_CODE:
            path = f"{CODE_DIR}/{stage}.py"
            content = await self._read_file_raw(path, limit=6000)
            exists = bool(content and not content.startswith("(file"))
            complete = exists and len(content) > 200 and "def " in content
            results[stage] = {
                "exists": exists,
                "complete": complete,
                "size": len(content) if exists else 0,
            }
        # Also check run_all.sh so we can extract retrieval_cmd later
        sh = await self._read_file_raw(f"{CODE_DIR}/run_all.sh", limit=2000)
        results["run_all.sh"] = {
            "exists": bool(sh and not sh.startswith("(file")),
            "content": sh if (sh and not sh.startswith("(file")) else "",
        }
        return results

    def _extract_retrieval_cmd(self, run_sh_content: str) -> str:
        """Pull the retrieval command out of an existing run_all.sh."""
        for line in run_sh_content.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("echo") \
                    or line.startswith("set ") or line.startswith("cd ") \
                    or line.startswith("python "):
                continue
            return line
        return f"echo 'No retrieval needed — data may already be present in {DATA_DIR}/'"

    # ── pre-phase 3: structured planning ─────────────────────────────────────

    async def _build_execution_spec(
        self,
        task: str,
        plan_md: str,
        extra_md: dict[str, str],
    ) -> ExecutionSpec | None:
        extra_block = (
            "\n\n".join(
                f"### {name}\n{content}" for name, content in extra_md.items()
            )
            or "(none)"
        )
        user = PLANNER_USER_TEMPLATE.format(
            task=task,
            plan_md=plan_md or "(plan.md not found — infer everything from task)",
            extra_md_block=extra_block,
        )
        try:
            spec_obj, _ = await llm_structured(
                prompt=user,
                response_model=ExecutionSpec,
                system=PLANNER_SYSTEM,
                temperature=0.2,
            )
        except Exception as exc:
            log.exception("smart_coding.planner.failed", error=repr(exc))
            await self.session.send_stream(
                self.name, f"Planner LLM failed: {exc}\n"
            )
            return None

        if not spec_obj.flow:
            spec_obj.flow = _default_flow()

        spec_dict = spec_obj.model_dump()
        spec_preview = json.dumps(
            {k: v for k, v in spec_dict.items() if k != "flow"}, indent=2
        )
        await self.session.send_stream(
            self.name,
            f"**Execution spec:**\n\n```json\n{spec_preview}\n```\n\n"
            f"**Flow:**\n\n```mermaid\n{spec_obj.flow.strip()}\n```\n\n",
        )
        try:
            flow_md = f"# Execution flow\n\n```mermaid\n{spec_obj.flow.strip()}\n```\n"
            await self._write_file_raw(".noteweave/execution_flow.md", flow_md)
        except Exception:
            pass
        return spec_obj

    # ── pre-phase 4: code generation ─────────────────────────────────────────

    async def _generate_all_code(
        self, spec: ExecutionSpec, workspace: str,
        extra_md: dict[str, str] | None = None,
        only_stages: list[str] | None = None,
    ) -> tuple[dict[str, str], str, str] | None:
        spec_dict = spec.model_dump()
        extra_md = extra_md or {}
        # Prefer instructions.md (explore output), fall back to context_exploration.md, then context_hypothesis.md
        instructions_block = (
            extra_md.get("instructions.md")
            or extra_md.get("context_exploration.md")
            or extra_md.get("context_hypothesis.md")
            or "(no experimental plan from explore phase)"
        )
        await self.session.send_stream(self.name, "## Generating experiment code\n\n")
        await self._bash_raw(f"mkdir -p {CODE_DIR} {DATA_DIR}")

        # retrieval command
        await self.session.send_stream(
            self.name, "**Step 1/4 — Retrieval command** (LLM)…\n"
        )
        retrieval_user = RETRIEVAL_USER_TEMPLATE.format(
            task=spec.task or "",
            data_source=spec.data_source or "(unspecified)",
            data_url=spec.data_url or "(unspecified)",
            gaps=", ".join(spec.gaps) if spec.gaps else "(none)",
        )
        try:
            retrieval_text, _ = await llm_response(
                prompt=retrieval_user,
                system=RETRIEVAL_SYSTEM.format(
                    workspace=workspace, data_dir=DATA_DIR
                ),
                temperature=0.2,
            )
        except Exception as exc:
            log.error("smart_coding.retrieval.llm_failed", error=repr(exc))
            await self.session.send_stream(
                self.name, f"Retrieval LLM failed: {exc}\n"
            )
            return None

        retrieval_cmd = _strip_fences(retrieval_text).strip()
        if not retrieval_cmd:
            retrieval_cmd = f"echo 'No retrieval needed — data may already be present in {DATA_DIR}/'"
        elif "cd " not in retrieval_cmd.split("&&", 1)[0]:
            safe_ws = workspace.replace('"', '\\"')
            retrieval_cmd = f'cd "{safe_ws}" && {retrieval_cmd}'

        await self.session.send_stream(
            self.name, f"```bash\n{retrieval_cmd}\n```\n\n"
        )

        # stage scripts
        generated_code: dict[str, str] = {}
        stages_to_run = only_stages if only_stages is not None else list(STAGES_WITH_CODE)
        for i, stage in enumerate(stages_to_run, start=2):
            await self.session.send_stream(
                self.name, f"**Step {i}/{len(stages_to_run) + 1} — `{stage}.py`** (LLM)…\n"
            )
            stage_user = STAGE_USER_TEMPLATE.format(
                stage=stage,
                code_dir=CODE_DIR,
                data_dir=DATA_DIR,
                spec_json=json.dumps(spec_dict, indent=2),
                instructions_block=instructions_block,
                artifacts_block="(none yet — code generation phase)",
            )
            try:
                code_text, _ = await llm_response(
                    prompt=stage_user,
                    system=STAGE_SYSTEM.format(
                        code_dir=CODE_DIR, data_dir=DATA_DIR
                    ),
                    temperature=0.2,
                )
            except Exception as exc:
                log.error(
                    "smart_coding.codegen.failed", stage=stage, error=repr(exc)
                )
                await self.session.send_stream(
                    self.name, f"Code LLM failed for `{stage}`: {exc}\n"
                )
                return None

            code = _strip_fences(code_text)
            if not code:
                await self.session.send_stream(
                    self.name, f"LLM returned empty code for `{stage}`.\n"
                )
                return None

            await self._write_file_raw(f"{CODE_DIR}/{stage}.py", code)
            generated_code[stage] = code
            preview = "\n".join(code.splitlines()[:50])
            tail = "…\n" if len(code.splitlines()) > 50 else ""
            await self.session.send_stream(
                self.name, f"```python\n{preview}\n{tail}```\n\n"
            )

        run_script = _build_run_script(workspace, retrieval_cmd)
        await self._write_file_raw(f"{CODE_DIR}/run_all.sh", run_script)
        await self.session.send_stream(
            self.name,
            f"**Shell script** saved to `{CODE_DIR}/run_all.sh`:\n"
            f"```bash\n{run_script}\n```\n\n",
        )
        return generated_code, retrieval_cmd, run_script

    # ── pre-phase 5: approval gate ────────────────────────────────────────────

    async def _ask_approval(self, run_script: str) -> bool:
        question = (
            "All code has been generated and previewed above.\n\n"
            "This will run shell commands and write files in your workspace.\n"
            "Reply **`yes`** to start execution, or **`no`** to abort."
        )
        await self.session.send_action(
            self.name, "ask_user", {"question": question, "kind": "free"}
        )
        answer = (
            await self.session.wait_user_answer(timeout=1800) or ""
        ).strip().lower()
        approved = answer in {"y", "yes", "ok", "go", "run", "approve", "auto"}
        await self.session.send_stream(
            self.name,
            "**APPROVED** — entering execution loop.\n\n"
            if approved
            else "**ABORTED** — no code was executed.\n",
        )
        return approved

    # ── main entry point ──────────────────────────────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        workspace = (self.session.workspace_path or ".").strip() or "."
        log.info(
            "smart_coding.start", workspace=workspace, task_chars=len(task or "")
        )

        # Phase 0 — context
        await self.session.send_stream(
            self.name, "**SmartCoding** — scanning `.noteweave/` for context…\n"
        )
        all_files, plan_md = await self._load_all_noteweave_context()
        ctx_names = list(all_files.keys())
        summary_line = (
            f"Found {len(ctx_names)} context file(s): "
            f"{', '.join(ctx_names) if ctx_names else '(none)'}\n\n"
        )
        await self.session.send_stream(self.name, summary_line)

        # Phase 1 — filter
        filtered = await self._filter_context(task, all_files)
        filtered_plan_md = filtered.get("plan.md", plan_md)
        filtered_extra = {k: v for k, v in filtered.items() if k != "plan.md"}

        # Phase 2 — env
        await self.session.send_stream(
            self.name, "Checking Python environment…\n"
        )
        coding_env = await self._load_env_from_context()
        if not coding_env.get("env_ready"):
            coding_env = await self._setup_env_interactive()
        else:
            await self.session.send_stream(
                self.name,
                f"Environment ready (from context): "
                f"`{coding_env.get('python_path', coding_env.get('venv_path', 'python'))}`\n\n",
            )
        self.session.state["coding_env"] = coding_env

        # Phase 2c — check for existing generated files
        await self.session.send_stream(self.name, f"Checking `{CODE_DIR}/` for existing scripts…\n")
        existing = await self._check_existing_code()
        stage_statuses = {s: existing[s] for s in STAGES_WITH_CODE}
        complete_stages = [s for s, v in stage_statuses.items() if v["complete"]]
        missing_stages  = [s for s, v in stage_statuses.items() if not v["exists"]]
        incomplete_stages = [s for s, v in stage_statuses.items()
                             if v["exists"] and not v["complete"]]

        skip_codegen = False
        retrieval_cmd_override: str | None = None

        if complete_stages:
            status_lines = "\n".join(
                f"- `{s}.py` — {'complete ✓' if existing[s]['complete'] else 'incomplete ✗' if existing[s]['exists'] else 'missing'}"
                f"{f' ({existing[s][\"size\"]} chars)' if existing[s].get('size') else ''}"
                for s in STAGES_WITH_CODE
            )
            question = (
                f"Found existing experiment scripts in `{CODE_DIR}/`:\n\n"
                f"{status_lines}\n\n"
                + (f"Missing: {', '.join(f'`{s}.py`' for s in missing_stages)}\n\n" if missing_stages else "")
                + (f"Incomplete: {', '.join(f'`{s}.py`' for s in incomplete_stages)}\n\n" if incomplete_stages else "")
                + "Reply:\n"
                "- **`resume`** — skip code generation, go straight to execution\n"
                "- **`regen`** — regenerate all scripts from scratch\n"
                + ("- **`fill`** — generate only missing/incomplete scripts\n" if missing_stages or incomplete_stages else "")
            )
            await self.session.send_action(self.name, "ask_user", {"question": question, "kind": "free"})
            reply = (await self.session.wait_user_answer(timeout=900) or "").strip().lower()

            if reply in {"resume", "r", "yes", "y", "skip"}:
                skip_codegen = True
                sh_content = existing.get("run_all.sh", {}).get("content", "")
                if sh_content:
                    retrieval_cmd_override = self._extract_retrieval_cmd(sh_content)
                await self.session.send_stream(
                    self.name, "Resuming from existing scripts — skipping code generation.\n\n"
                )
            elif reply in {"fill", "f"} and (missing_stages or incomplete_stages):
                # Mark only broken/missing stages for regeneration, treat complete ones as done
                await self.session.send_stream(
                    self.name,
                    f"Will regenerate: {', '.join(f'`{s}.py`' for s in missing_stages + incomplete_stages)}\n\n"
                )
            else:
                await self.session.send_stream(self.name, "Regenerating all scripts.\n\n")

        # Phase 3 — plan (always run so we have spec for the enriched task)
        await self.session.send_stream(self.name, "Planning experiment (LLM)…\n")
        spec = await self._build_execution_spec(task, filtered_plan_md, filtered_extra)
        if spec is None:
            return AgentResult(error="smart_coding: planner LLM failed.")

        # Phase 4 — codegen (skipped if resuming)
        if skip_codegen:
            sh_content = existing.get("run_all.sh", {}).get("content", "")
            retrieval_cmd = retrieval_cmd_override or f"echo 'No retrieval needed — data may already be present in {DATA_DIR}/'"
            run_script = sh_content or _build_run_script(workspace, retrieval_cmd)
        else:
            # fill path: only regenerate broken/missing; fresh run: all stages
            if complete_stages and (missing_stages or incomplete_stages):
                stages_to_generate: list[str] | None = missing_stages + incomplete_stages
            else:
                stages_to_generate = None  # generate all
            gen_result = await self._generate_all_code(
                spec, workspace, extra_md=filtered_extra, only_stages=stages_to_generate
            )
            if gen_result is None:
                return AgentResult(error="smart_coding: code generation failed.")
            _, retrieval_cmd, run_script = gen_result

        # Phase 5 — approval
        approved = await self._ask_approval(run_script)
        if not approved:
            return AgentResult(output={"aborted": True})

        # Phase 6 — enter ReACT loop with enriched task
        enriched_task = _build_enriched_task(
            original_task=task,
            filtered_files=filtered,
            coding_env=coding_env,
            spec=spec,
            retrieval_cmd=retrieval_cmd,
        )
        log.info(
            "smart_coding.react_loop_start",
            enriched_chars=len(enriched_task),
            env_ready=coding_env.get("env_ready"),
            spec_task_preview=spec.task[:120],
        )
        return await super().run(enriched_task, context)

    # ── context persistence (overrides base) ─────────────────────────────────

    async def _save_stage_context(self, result: dict) -> None:
        env_info = self.session.state.get("coding_env", {})
        context_data = {**result, **env_info}
        summary = json.dumps(context_data, indent=2, default=str)[:3000]
        content = (
            f"<!-- Updated: {datetime.now().isoformat()} -->\n"
            f"## Coding Agent Context\n\n```json\n{summary}\n```"
        )
        try:
            await self._write_file_raw(".noteweave/context_coding.md", content)
        except Exception:
            pass


# ── module-level helpers ──────────────────────────────────────────────────────

_FENCE_RE = re.compile(
    r"^```(?:python|bash|sh)?\s*\n?|\n?```\s*$", re.MULTILINE
)


def _strip_fences(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = _FENCE_RE.sub("", s)
    return s.strip()


def _default_flow() -> str:
    return (
        "flowchart TD\n"
        "    A([plan.md]) --> B[retrieval]\n"
        "    B --> C[process_data]\n"
        "    C --> D[train]\n"
        "    D --> E[evaluate]\n"
        "    E --> F([report])\n"
    )


def _build_run_script(workspace: str, retrieval_cmd: str) -> str:
    safe_ws = workspace.replace("'", "'\\''")
    return f"""#!/usr/bin/env bash
set -euo pipefail
cd '{safe_ws}'

echo "=== [1/4] Retrieval ==="
{retrieval_cmd}

echo "=== [2/4] Process data ==="
python {CODE_DIR}/process_data.py

echo "=== [3/4] Train ==="
python {CODE_DIR}/train.py

echo "=== [4/4] Evaluate ==="
python {CODE_DIR}/evaluate.py

echo "=== Done ==="
"""


def _build_enriched_task(
    original_task: str,
    filtered_files: dict[str, str],
    coding_env: dict,
    spec: ExecutionSpec,
    retrieval_cmd: str,
) -> str:
    ctx_parts = [
        f"### {name}\n{content}" for name, content in filtered_files.items()
    ]
    context_block = (
        "\n\n".join(ctx_parts)
        if ctx_parts
        else "(no .noteweave context files found)"
    )

    venv_path = coding_env.get("venv_path", "")
    python_path = coding_env.get("python_path", "")
    pkg_mgr = coding_env.get("package_manager", "pip")

    if venv_path:
        env_block = (
            f"- venv_path: `{venv_path}`\n"
            f"- python_path: `{python_path}`\n"
            f"- package_manager: `{pkg_mgr}`\n"
            f"- gpu_info: {coding_env.get('gpu_info', 'unknown')}\n"
        )
        run_python = f"source {venv_path}/bin/activate && python"
        install_cmd = f"source {venv_path}/bin/activate && {pkg_mgr} install <pkg>"
        env_instruction = (
            f"Run stages with:\n  `{run_python} {CODE_DIR}/<stage>.py`\n"
            f"Install packages with:\n  `{install_cmd}`"
        )
    elif python_path:
        env_block = f"- python_path: `{python_path}` (system python, no venv)\n"
        env_instruction = (
            f"Run stages with:\n  `{python_path} {CODE_DIR}/<stage>.py`"
        )
    else:
        env_block = "- (no env configured — use python from PATH)\n"
        env_instruction = f"Run stages with:\n  `python {CODE_DIR}/<stage>.py`"

    spec_dict = spec.model_dump()
    spec_lines = "\n".join(
        f"- **{k}**: {v}"
        for k, v in spec_dict.items()
        if k != "flow" and v
    )

    return (
        f"{original_task}\n\n"
        f"---\n\n"
        f"## Workspace context (.noteweave/)\n\n"
        f"{context_block}\n\n"
        f"---\n\n"
        f"## Execution Specification\n\n"
        f"{spec_lines}\n\n"
        f"## Flow\n\n"
        f"```mermaid\n{spec.flow.strip()}\n```\n\n"
        f"---\n\n"
        f"## Environment (DO NOT re-check or re-create)\n\n"
        f"{env_block}\n"
        f"{env_instruction}\n\n"
        f"---\n\n"
        f"## Pre-generated scripts (reviewed and approved by user)\n\n"
        f"Scripts are already written. Execute in this order:\n\n"
        f"1. **Retrieval**: `{retrieval_cmd}`\n"
        f"2. **process_data**: run `{CODE_DIR}/process_data.py`\n"
        f"3. **train**: run `{CODE_DIR}/train.py`\n"
        f"4. **evaluate**: run `{CODE_DIR}/evaluate.py`\n\n"
        f"After each stage exits 0, call `verify_stage_artifacts(stage='<name>')` "
        f"to confirm the result JSON is correct.\n"
        f"Fix failures inline (read error → patch script → re-run, max 3 attempts).\n"
        f"When all stages are done, call `finish` with a metrics summary.\n"
    )
