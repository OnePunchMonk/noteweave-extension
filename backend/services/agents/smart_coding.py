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
from services.llm.client import LLM
from utils.llm_utils import GENERAL_MODEL
from core.byok_context import pick_infra_model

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


class PreflightResult(BaseModel):
    estimated_gpu_gb: float | None = None
    estimated_ram_gb: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    ok_to_proceed: bool = True


# ── The agent ─────────────────────────────────────────────────────────────────


class SmartCodingAgent(ReACTAgent):
    name = "smart_coding"
    static_prompt = SMART_CODING_STATIC
    llm_provider = "openai"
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
            decision = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.1).structured(
                system=CONTEXT_FILTER_SYSTEM,
                user=user_prompt,
                response_model=ContextFilterDecision,
                label="smart_coding.context_filter",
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

    # ── system probing ───────────────────────────────────────────────────────

    async def _probe_system_info(self, python_path: str) -> dict:
        """Collect GPU, CUDA, RAM, CPU info using the resolved python interpreter."""
        gpu_r = await self._bash_raw(
            "nvidia-smi --query-gpu=name,memory.total,memory.free "
            "--format=csv,noheader,nounits 2>/dev/null || echo NO_GPU"
        )
        gpu_raw = (gpu_r.get("stdout") or "").strip()

        cuda_r = await self._bash_raw(
            f'"{python_path}" -c '
            '"import torch; '
            'print(\'CUDA:\', torch.cuda.is_available(), torch.cuda.device_count(), '
            'torch.version.cuda if torch.cuda.is_available() else \'N/A\')" '
            "2>/dev/null || echo NO_TORCH"
        )
        cuda_raw = (cuda_r.get("stdout") or "").strip()

        ram_r = await self._bash_raw(
            "free -m 2>/dev/null | awk '/^Mem:/{print \"RAM_TOTAL_MB:\", $2, \"RAM_FREE_MB:\", $7}' || "
            "sysctl -n hw.memsize 2>/dev/null | awk '{print \"RAM_TOTAL_MB:\", $1/1024/1024}' || "
            "echo RAM_UNKNOWN"
        )
        ram_raw = (ram_r.get("stdout") or "").strip()

        cpu_r = await self._bash_raw("nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 1")
        cpu_raw = (cpu_r.get("stdout") or "1").strip().splitlines()[0]

        cuda_available = "True" in cuda_raw and "NO_TORCH" not in cuda_raw
        has_gpu = "NO_GPU" not in gpu_raw and gpu_raw

        # Parse free VRAM (MiB) from nvidia-smi output: "name, total, free"
        vram_free_mb: int | None = None
        if has_gpu:
            for line in gpu_raw.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    try:
                        vram_free_mb = int(parts[2])
                        break
                    except ValueError:
                        pass

        return {
            "gpu_raw": gpu_raw if has_gpu else "No GPU detected",
            "cuda_raw": cuda_raw,
            "ram_raw": ram_raw,
            "cpu_count": cpu_raw,
            "cuda_available": cuda_available,
            "vram_free_mb": vram_free_mb,
        }

    async def _discover_envs_llm(self, hint: str) -> str:
        """List conda envs + common venv dirs, then ask the LLM to pick the best match."""
        conda_r = await self._bash_raw(
            "conda env list 2>/dev/null || "
            "mamba env list 2>/dev/null || "
            "echo NO_CONDA"
        )
        conda_list = (conda_r.get("stdout") or "").strip()

        venv_r = await self._bash_raw(
            r"find ~ /opt /usr/local -maxdepth 5 \( -name 'python3' -o -name 'python' \) 2>/dev/null "
            "| grep -E '/(bin|Scripts)/' | head -30"
        )
        venv_list = (venv_r.get("stdout") or "").strip() or "(none found)"

        prompt = (
            f'The user wants a Python environment matching: "{hint}"\n\n'
            f"Available conda environments:\n{conda_list}\n\n"
            f"Python interpreters found on this machine:\n{venv_list}\n\n"
            "Return ONLY the absolute path to the best-matching Python interpreter "
            "(e.g. /home/user/miniconda3/envs/torchenv/bin/python). "
            'If nothing matches, return the string "none".'
        )
        try:
            text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.0).complete(
                system="You are a Python environment resolver. Output only a single absolute path or 'none'. No prose.",
                user=prompt,
                label="smart_coding.resolve_python",
            )
            return text.strip().strip('"').strip("'")
        except Exception:
            return "none"

    async def _preflight_checks(self, spec: "ExecutionSpec", sys_info: dict) -> "PreflightResult":
        """LLM estimates peak memory from spec + hardware and flags risks."""
        prompt = (
            "Given this ML experiment spec and system resources, estimate peak memory "
            "and flag any risks.\n\n"
            f"Spec:\n{json.dumps(spec.model_dump(), indent=2)}\n\n"
            f"Hardware:\n"
            f"  GPU: {sys_info.get('gpu_raw', 'unknown')}\n"
            f"  CUDA: {sys_info.get('cuda_raw', 'unknown')}\n"
            f"  RAM: {sys_info.get('ram_raw', 'unknown')}\n"
            f"  CPUs: {sys_info.get('cpu_count', 'unknown')}\n"
            f"  VRAM free (MiB): {sys_info.get('vram_free_mb', 'unknown')}\n\n"
            "Return a PreflightResult JSON. "
            "Only add warnings for genuine resource constraints. Be concise."
        )
        try:
            result = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.1).structured(
                system="You are an ML infrastructure engineer. Estimate memory and flag risks conservatively.",
                user=prompt,
                response_model=PreflightResult,
                label="smart_coding.preflight",
            )
            return result
        except Exception as exc:
            log.warning("smart_coding.preflight.failed", error=repr(exc))
            return PreflightResult(warnings=[f"Preflight check unavailable: {exc}"])

    # ── pre-phase 2b: interactive env setup ──────────────────────────────────

    async def _resolve_python_path(self, venv_path: str) -> str | None:
        """Try bin/python then Scripts/python; return path or None."""
        for candidate in (f"{venv_path}/bin/python", f"{venv_path}/Scripts/python"):
            r = await self._bash_raw(f'"{candidate}" --version 2>&1')
            if r.get("exit_code", 0) == 0:
                return candidate
        return None

    async def _setup_env_interactive(self) -> dict:
        workspace = (self.session.workspace_path or ".").strip() or "."

        # Discover available envs upfront so the user can pick by name/number
        await self.session.send_stream(self.name, "Scanning for Python environments…\n")
        conda_r = await self._bash_raw(
            "conda env list 2>/dev/null || mamba env list 2>/dev/null || echo NO_CONDA"
        )
        conda_raw = (conda_r.get("stdout") or "").strip()
        conda_envs = [
            ln for ln in conda_raw.splitlines()
            if ln and not ln.startswith("#") and "NO_CONDA" not in ln
        ]

        options_block = (
            "**Available conda/mamba environments:**\n"
            + "\n".join(f"  {i+1}. {e}" for i, e in enumerate(conda_envs))
            + "\n\n"
            if conda_envs else ""
        )

        await self.session.send_stream(
            self.name,
            f"**No Python environment found in context.**\n\n"
            f"{options_block}"
            "Choose:\n"
            "- **`a`** — create a new `.venv` in your workspace\n"
            "- **`c`** — use system python\n"
            "- **A number** (from the list above) — use that conda env\n"
            "- **A path or description** — e.g. `/opt/envs/myenv` or `torch env with cuda`\n\n",
        )
        await self.session.send_action(
            self.name, "ask_user",
            {"question": "Python env: a / c / number / path / description?"},
        )
        reply = (await self.session.wait_user_answer(timeout=300) or "").strip()
        reply_lower = reply.lower()

        python_path: str | None = None
        venv_path = ""

        if reply_lower in {"a", "create", "new"} or reply_lower.startswith("a "):
            # Create new venv
            venv_path = f"{workspace}/.venv"
            await self.session.send_stream(self.name, f"Creating venv at `{venv_path}`…\n")
            r = await self._bash_raw(f"python3 -m venv {venv_path}")
            if r.get("exit_code", 0) != 0:
                err = (r.get("stderr") or r.get("stdout") or "")[:300]
                await self.session.send_stream(
                    self.name, f"Venv creation failed: `{err}`\nFalling back to system python.\n"
                )
                r2 = await self._bash_raw("which python3 2>/dev/null || which python || echo python")
                python_path = (r2.get("stdout") or "python").strip().splitlines()[0]
                venv_path = ""
            else:
                python_path = await self._resolve_python_path(venv_path)

        elif reply_lower in {"c", "system"} or reply_lower.startswith("system"):
            r = await self._bash_raw("which python3 2>/dev/null || which python || echo python")
            python_path = (r.get("stdout") or "python").strip().splitlines()[0]
            venv_path = ""

        elif reply.isdigit() and conda_envs:
            # User picked by number from the discovered list
            idx = int(reply) - 1
            if 0 <= idx < len(conda_envs):
                # conda env list line format: "name  *  /path" or "name  /path"
                parts = conda_envs[idx].split()
                env_path = parts[-1] if parts else ""
                python_path = await self._resolve_python_path(env_path)
                venv_path = env_path
                if not python_path:
                    # Path from conda list couldn't be resolved — use env name as hint
                    env_name = parts[0] if parts else reply
                    await self.session.send_stream(
                        self.name, f"Could not find python in `{env_path}`. Trying LLM discovery for `{env_name}`…\n"
                    )
                    discovered = await self._discover_envs_llm(env_name)
                    if discovered and discovered != "none" and discovered.startswith("/"):
                        python_path = discovered
                        venv_path = discovered.replace("/bin/python", "").replace("/Scripts/python", "")

        if not python_path:
            # reply is a path or a fuzzy description — try direct first, then LLM
            looks_like_path = reply.startswith(("/", "~", ".")) or "/" in reply
            if looks_like_path:
                venv_path = reply
                python_path = await self._resolve_python_path(venv_path)

            if not python_path:
                await self.session.send_stream(
                    self.name, f"Looking up `{reply}` via LLM env discovery…\n"
                )
                discovered = await self._discover_envs_llm(reply)
                if discovered and discovered != "none" and discovered.startswith("/"):
                    python_path = discovered
                    venv_path = discovered.replace("/bin/python", "").replace("/Scripts/python", "")
                    await self.session.send_stream(
                        self.name, f"Resolved to: `{python_path}`\n"
                    )
                else:
                    # Last resort: system python
                    r = await self._bash_raw("which python3 2>/dev/null || which python || echo python")
                    python_path = (r.get("stdout") or "python").strip().splitlines()[0]
                    venv_path = ""
                    await self.session.send_stream(
                        self.name, f"No match found — falling back to system python: `{python_path}`\n"
                    )

        # Probe system info now that we have a confirmed python
        await self.session.send_stream(self.name, "Probing system hardware…\n")
        sys_info = await self._probe_system_info(python_path)
        cuda_line = (
            f"CUDA available: {sys_info['cuda_available']} | "
            f"GPU: {sys_info['gpu_raw'].splitlines()[0] if sys_info['gpu_raw'] != 'No GPU detected' else 'none'}"
        )
        await self.session.send_stream(self.name, f"{cuda_line}\n\n")

        env: dict = {
            "env_ready": True,
            "venv_path": venv_path,
            "python_path": python_path,
            "package_manager": "pip",
            **sys_info,
        }
        await self._persist_env(env)
        await self.session.send_stream(self.name, f"Environment ready: `{python_path}`\n")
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
            spec_obj = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).structured(
                system=PLANNER_SYSTEM,
                user=user,
                response_model=ExecutionSpec,
                label="smart_coding.planner",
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
        sys_info: dict | None = None,
    ) -> tuple[dict[str, str], str, str] | None:
        spec_dict = spec.model_dump()
        extra_md = extra_md or {}
        sys_info = sys_info or {}
        instructions_block = (
            extra_md.get("instructions.md")
            or extra_md.get("context_exploration.md")
            or extra_md.get("context_hypothesis.md")
            or "(no experimental plan from explore phase)"
        )
        # Build a concise hardware summary for the stage prompts
        sys_info_block = (
            f"- CUDA available: {sys_info.get('cuda_available', 'unknown')}\n"
            f"- GPU: {(sys_info.get('gpu_raw') or 'none').splitlines()[0]}\n"
            f"- VRAM free (MiB): {sys_info.get('vram_free_mb', 'unknown')}\n"
            f"- RAM: {sys_info.get('ram_raw', 'unknown')}\n"
            f"- CPUs: {sys_info.get('cpu_count', 'unknown')}"
        ) if sys_info else "(hardware info not available)"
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
            retrieval_text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                system=RETRIEVAL_SYSTEM.format(
                    workspace=workspace, data_dir=DATA_DIR
                ),
                user=retrieval_user,
                label="smart_coding.retrieval",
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
                sys_info_block=sys_info_block,
                spec_json=json.dumps(spec_dict, indent=2),
                instructions_block=instructions_block,
                artifacts_block="(none yet — code generation phase)",
            )
            try:
                code_text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                    system=STAGE_SYSTEM.format(
                        code_dir=CODE_DIR, data_dir=DATA_DIR,
                        sys_info_block=sys_info_block,
                    ),
                    user=stage_user,
                    label="smart_coding.code_stage",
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

    async def _ask_approval(
        self, run_script: str, spec: "ExecutionSpec | None", sys_info: dict
    ) -> bool:
        # Pre-flight checks before showing the approval prompt
        await self.session.send_stream(self.name, "Running pre-flight checks…\n")
        preflight = await self._preflight_checks(spec, sys_info) if spec is not None \
            else PreflightResult(warnings=[], ok_to_proceed=True)

        preflight_block = ""
        if preflight.warnings:
            lines = "\n".join(f"- ⚠ {w}" for w in preflight.warnings)
            preflight_block = f"**Pre-flight warnings:**\n{lines}\n\n"
        if preflight.estimated_ram_gb:
            preflight_block += (
                f"Estimated peak RAM: **{preflight.estimated_ram_gb:.1f} GB**"
                + (f" | GPU VRAM: **{preflight.estimated_gpu_gb:.1f} GB**" if preflight.estimated_gpu_gb else "")
                + "\n\n"
            )
        if preflight_block:
            await self.session.send_stream(self.name, preflight_block)

        proceed_note = "" if preflight.ok_to_proceed else (
            "> ⚠ Pre-flight check suggests resources may be insufficient. "
            "Proceed with caution.\n\n"
        )
        question = (
            "All code has been generated and previewed above.\n\n"
            f"{proceed_note}"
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
        is_resume = bool(coding_env.get("env_ready"))  # cached env = prior session
        if not is_resume:
            coding_env = await self._setup_env_interactive()
        else:
            python_path_cached = coding_env.get("python_path") or "python3"
            await self.session.send_stream(
                self.name,
                f"Environment ready (from context): `{python_path_cached}`\n",
            )
            # Re-probe hardware — GPU/RAM state may have changed since last run
            await self.session.send_stream(self.name, "Re-probing system hardware…\n")
            fresh_sys = await self._probe_system_info(python_path_cached)
            coding_env.update(fresh_sys)
            cuda_line = (
                f"CUDA available: {fresh_sys['cuda_available']} | "
                f"GPU: {fresh_sys['gpu_raw'].splitlines()[0] if fresh_sys['gpu_raw'] != 'No GPU detected' else 'none'}\n\n"
            )
            await self.session.send_stream(self.name, cuda_line)
            await self._persist_env(coding_env)
        self.session.state["coding_env"] = coding_env
        sys_info = {k: coding_env.get(k) for k in (
            "gpu_raw", "cuda_raw", "ram_raw", "cpu_count", "cuda_available", "vram_free_mb"
        )}

        # Phase 2c — check for existing generated files (resume sessions only)
        existing: dict = {}
        if is_resume:
            await self.session.send_stream(self.name, f"Checking `{CODE_DIR}/` for existing scripts…\n")
            existing = await self._check_existing_code()
        stage_statuses = {s: existing.get(s, {"exists": False, "complete": False}) for s in STAGES_WITH_CODE}
        complete_stages = [s for s, v in stage_statuses.items() if v["complete"]]
        missing_stages  = [s for s, v in stage_statuses.items() if not v["exists"]]
        incomplete_stages = [s for s, v in stage_statuses.items()
                             if v["exists"] and not v["complete"]]

        skip_codegen = False
        retrieval_cmd_override: str | None = None

        if complete_stages:
            status_lines = "\n".join(
                "- `{s}.py` — {state}{size}".format(
                    s=s,
                    state="complete ✓" if existing[s]["complete"] else "incomplete ✗" if existing[s]["exists"] else "missing",
                    size=" ({} chars)".format(existing[s]["size"]) if existing[s].get("size") else "",
                )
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

        spec: ExecutionSpec | None = None

        if skip_codegen:
            # Phase 3 skipped — scripts exist, go straight to execution
            sh_content = existing.get("run_all.sh", {}).get("content", "")
            retrieval_cmd = retrieval_cmd_override or f"echo 'No retrieval needed — data may already be present in {DATA_DIR}/'"
            run_script = sh_content or _build_run_script(workspace, retrieval_cmd)
        else:
            # Phase 3 — plan
            await self.session.send_stream(self.name, "Planning experiment (LLM)…\n")
            spec = await self._build_execution_spec(task, filtered_plan_md, filtered_extra)
            if spec is None:
                return AgentResult(error="smart_coding: planner LLM failed.")

            # Phase 4 — codegen
            if complete_stages and (missing_stages or incomplete_stages):
                stages_to_generate: list[str] | None = missing_stages + incomplete_stages
            else:
                stages_to_generate = None  # generate all
            gen_result = await self._generate_all_code(
                spec, workspace, extra_md=filtered_extra,
                only_stages=stages_to_generate, sys_info=sys_info,
            )
            if gen_result is None:
                return AgentResult(error="smart_coding: code generation failed.")
            _, retrieval_cmd, run_script = gen_result

        # Phase 5 — approval (includes pre-flight checks)
        approved = await self._ask_approval(run_script, spec=spec, sys_info=sys_info)
        if not approved:
            return AgentResult(output={"aborted": True})

        # Phase 6 — enter ReACT loop
        if spec is not None:
            enriched_task = _build_enriched_task(
                original_task=task,
                filtered_files=filtered,
                coding_env=coding_env,
                spec=spec,
                retrieval_cmd=retrieval_cmd,
            )
        else:
            enriched_task = _build_resume_task(
                original_task=task,
                filtered_files=filtered,
                coding_env=coding_env,
                existing_stages=complete_stages,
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


def _build_resume_task(
    original_task: str,
    filtered_files: dict[str, str],
    coding_env: dict,
    existing_stages: list[str],
    retrieval_cmd: str,
) -> str:
    """Minimal enriched task for the resume path — scripts already exist."""
    ctx_parts = [f"### {n}\n{c}" for n, c in filtered_files.items()]
    context_block = "\n\n".join(ctx_parts) or "(no .noteweave context files found)"

    venv_path = coding_env.get("venv_path", "")
    python_path = coding_env.get("python_path", "python")
    if venv_path:
        run_python = f"source {venv_path}/bin/activate && python"
        install_cmd = f"source {venv_path}/bin/activate && pip install <pkg>"
    else:
        run_python = python_path
        install_cmd = f"{python_path} -m pip install <pkg>"

    stages_block = "\n".join(
        f"{i+1}. **{s}**: `{run_python} {CODE_DIR}/{s}.py`"
        for i, s in enumerate(existing_stages)
    )

    return (
        f"{original_task}\n\n"
        f"---\n\n"
        f"## Workspace context (.noteweave/)\n\n"
        f"{context_block}\n\n"
        f"---\n\n"
        f"## Resume — scripts already exist and were approved by the user\n\n"
        f"All stage scripts in `{CODE_DIR}/` are present. Do NOT regenerate them.\n"
        f"Execute in order:\n\n"
        f"0. **Retrieval**: `{retrieval_cmd}`\n"
        f"{stages_block}\n\n"
        f"## Environment (DO NOT re-create)\n\n"
        f"- python: `{python_path}`\n"
        f"- run with: `{run_python} {CODE_DIR}/<stage>.py`\n"
        f"- install: `{install_cmd}`\n\n"
        f"After each stage exits 0, call `verify_stage_artifacts(stage='<name>')`.\n"
        f"Fix failures inline (read error → patch → re-run, max 3 attempts per stage).\n"
        f"When all stages complete, call `finish` with a metrics summary.\n"
    )
