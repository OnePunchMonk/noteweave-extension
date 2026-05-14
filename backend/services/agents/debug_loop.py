"""
agents/debug_loop.py — Interactive debugging loop for failing execution stages.

When a stage script exits non-zero, DebugLoop takes over:
  1. GPT analyzes the error and streams a diagnosis.
  2. The user is asked for guidance (or can just press yes).
  3. GPT decides the next action: run a shell command, patch the code, or abort.
  4. The action executes; the stage reruns.
  5. Cycle repeats until exit_code == 0 or the user/GPT aborts.

The loop persists its state to .noteweave/debug_{stage}.json after every turn
so that a worker restart can resume from where it left off.

LangGraph / langchain_core are imported lazily inside _build_graph().
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Literal, TypedDict

from pydantic import BaseModel, Field

from core.logger import get_logger
from services.agents.prompts.debug_loop import (
    DEBUG_ANALYZER_SYSTEM,
    DEBUG_ANALYZER_USER_TEMPLATE,
    DEBUG_DECISION_SYSTEM,
    DEBUG_DECISION_USER_TEMPLATE,
    DEBUG_PATCHER_SYSTEM,
    DEBUG_PATCHER_USER_TEMPLATE,
)
from services.llm.client import LLM
from utils.llm_utils import GENERAL_MODEL
from core.byok_context import pick_infra_model

log = get_logger(__name__)

# ── constants ─────────────────────────────────────────────────────────────────

CODE_DIR = "experiment"
DEFAULT_MAX_TURNS = 10
BASH_TIMEOUT_S = 600

_BAD_PATTERNS = [
    r"\brm\s+-rf\b",
    r"\bsudo\b",
    r":\(\)\s*\{",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r">\s*/dev/sd",
]

_FENCE_RE = re.compile(r"^```(?:python|bash|sh)?\s*\n?|\n?```\s*$", re.MULTILINE)

# Only explicit abort phrases — avoid treating "no" as abort when user is answering guidance.
ABORT_WORDS = {"abort", "stop", "cancel", "quit"}


# ── helpers ───────────────────────────────────────────────────────────────────


def _is_safe_bash(cmd: str) -> tuple[bool, str]:
    for pat in _BAD_PATTERNS:
        if re.search(pat, cmd):
            return False, f"Blocked: matched unsafe pattern {pat!r}"
    return True, ""


def _strip_fences(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = _FENCE_RE.sub("", s)
    return s.strip()


def _tail(text: str, n: int = 2000) -> str:
    s = text or ""
    return s if len(s) <= n else "…\n" + s[-n:]


# ── Pydantic models ───────────────────────────────────────────────────────────


class DebugAction(BaseModel):
    action_type: Literal["run_cmd", "patch_code", "abort"] = Field(
        description="What to do next."
    )
    command: str = Field(
        default="",
        description="Shell command to run (for run_cmd only).",
    )
    updates_run_cmd: bool = Field(
        default=False,
        description=(
            "True when `command` IS the new way to invoke the stage "
            "(e.g. 'conda run -n torchenv python experiment/train.py'). "
            "False for preparatory commands (pip install, wget, etc.)."
        ),
    )
    patch_instruction: str = Field(
        default="",
        description="Concise technical instruction for the code patcher (patch_code only).",
    )
    reasoning: str = Field(default="", description="One-sentence reason for this choice.")


# ── LangGraph state ───────────────────────────────────────────────────────────


class DebugState(TypedDict, total=False):
    # fixed across the session
    stage: str
    code_path: str
    workspace: str
    # mutable within the session
    code: str           # current file contents (updated by patch_code)
    cmd: str            # current invocation (updated when updates_run_cmd=True)
    stdout: str
    stderr: str
    exit_code: int
    # conversation
    history: list       # list of {"role": str, "content": str}
    actions_log: list   # one-liner per action taken
    turn: int
    max_turns: int
    # termination
    resolved: bool
    abort: bool
    last_action: dict   # most-recent DebugAction as dict (for routing)


# ── result returned to caller ─────────────────────────────────────────────────


@dataclass
class DebugLoopResult:
    resolved: bool
    final_code: str
    final_cmd: str
    bash_result: dict   # {"stdout": ..., "stderr": ..., "exit_code": ...}


# ── main class ────────────────────────────────────────────────────────────────


class DebugLoop:
    """Interactive LangGraph debug loop for a single failing stage."""

    PERSIST_PATH_TEMPLATE = ".noteweave/debug_{stage}.json"

    def __init__(self, session, stage: str, code: str, code_path: str, cmd: str, workspace: str):
        self.session = session
        self.stage = stage
        self.code = code
        self.code_path = code_path
        self.cmd = cmd
        self.workspace = workspace
        self.agent_name = "execution"

    # ── public entry point ────────────────────────────────────────────────────

    async def run(self, stdout: str, stderr: str, exit_code: int) -> DebugLoopResult:
        """Start (or resume) the debug loop for a failed stage run."""
        try:
            from langgraph.graph import END, START, StateGraph
        except ImportError as exc:
            log.error("debug_loop.deps_missing", error=repr(exc))
            return DebugLoopResult(
                resolved=False,
                final_code=self.code,
                final_cmd=self.cmd,
                bash_result={"stdout": stdout, "stderr": stderr, "exit_code": exit_code},
            )

        log.info(
            "debug_loop.start",
            stage=self.stage,
            exit_code=exit_code,
            stderr_tail=_tail(stderr, 200),
        )

        initial = await self._build_initial_state(stdout, stderr, exit_code)
        app = self._build_graph()

        try:
            out = await app.ainvoke(initial)
        except Exception as exc:
            log.exception("debug_loop.graph_failed", stage=self.stage, error=repr(exc))
            out = initial
            out["abort"] = True

        resolved = bool(out.get("resolved"))
        final_code = out.get("code", self.code)
        final_cmd = out.get("cmd", self.cmd)
        bash_result = {
            "stdout": out.get("stdout", ""),
            "stderr": out.get("stderr", ""),
            "exit_code": out.get("exit_code", exit_code),
        }

        log.info(
            "debug_loop.finished",
            stage=self.stage,
            resolved=resolved,
            turns=out.get("turn", 0),
            actions=out.get("actions_log", []),
        )

        # Clean up persist file on success; keep it on abort for diagnostics
        if resolved:
            await self._delete_persist(self.stage)

        return DebugLoopResult(
            resolved=resolved,
            final_code=final_code,
            final_cmd=final_cmd,
            bash_result=bash_result,
        )

    # ── state initialiser (with resume support) ───────────────────────────────

    async def _build_initial_state(self, stdout: str, stderr: str, exit_code: int) -> DebugState:
        saved = await self._load_persist(self.stage)
        if saved:
            n_turns = len(saved.get("actions_log", []))
            await self.session.send_stream(
                self.agent_name,
                f"Resuming debug session for `{self.stage}` — "
                f"{n_turns} turn(s) already attempted.\n"
                + (
                    "\n".join(f"  - {a}" for a in saved["actions_log"])
                    if saved.get("actions_log")
                    else ""
                )
                + "\n",
            )
            log.info("debug_loop.resumed", stage=self.stage, prior_turns=n_turns)
            return DebugState(
                stage=self.stage,
                code_path=self.code_path,
                workspace=self.workspace,
                code=saved.get("code", self.code),
                cmd=saved.get("cmd", self.cmd),
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                history=saved.get("history", []),
                actions_log=saved.get("actions_log", []),
                turn=saved.get("turn", 0),
                max_turns=DEFAULT_MAX_TURNS,
                resolved=False,
                abort=False,
                last_action={},
            )

        return DebugState(
            stage=self.stage,
            code_path=self.code_path,
            workspace=self.workspace,
            code=self.code,
            cmd=self.cmd,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            history=[],
            actions_log=[],
            turn=0,
            max_turns=DEFAULT_MAX_TURNS,
            resolved=False,
            abort=False,
            last_action={},
        )

    # ── graph wiring ──────────────────────────────────────────────────────────

    def _build_graph(self):
        from langgraph.graph import END, START, StateGraph

        g = StateGraph(DebugState)
        g.add_node("analyze_error", self._n_analyze_error)
        g.add_node("ask_user", self._n_ask_user)
        g.add_node("decide_action", self._n_decide_action)
        g.add_node("execute_cmd", self._n_execute_cmd)
        g.add_node("patch_code", self._n_patch_code)
        g.add_node("run_stage", self._n_run_stage)

        # Entry: always start by analyzing the current error
        g.add_edge(START, "analyze_error")
        g.add_edge("analyze_error", "ask_user")
        g.add_edge("ask_user", "decide_action")

        g.add_conditional_edges(
            "decide_action",
            self._route_action,
            {"run_cmd": "execute_cmd", "patch_code": "patch_code", "abort": END},
        )

        # After a preparatory cmd: run the stage; after an interpreter-change cmd:
        # check route_run directly (result already captured by execute_cmd)
        g.add_conditional_edges(
            "execute_cmd",
            self._route_after_cmd,
            {
                "run_stage": "run_stage",
                "check_result": "analyze_error",
                "resolved": END,
                "abort": END,
            },
        )

        g.add_edge("patch_code", "run_stage")

        g.add_conditional_edges(
            "run_stage",
            self._route_run,
            {"resolved": END, "continue": "analyze_error", "abort": END},
        )

        return g.compile()

    # ── routing helpers ───────────────────────────────────────────────────────

    def _route_action(self, state: DebugState) -> str:
        if state.get("abort"):
            return "abort"
        action = state.get("last_action") or {}
        return action.get("action_type", "abort")

    def _route_after_cmd(self, state: DebugState) -> str:
        if state.get("abort"):
            return "abort"
        action = state.get("last_action") or {}
        if action.get("updates_run_cmd"):
            # The shell command was the stage invocation itself.
            if state.get("resolved") or state.get("exit_code", 1) == 0:
                return "resolved"
            return "check_result"
        return "run_stage"

    def _route_run(self, state: DebugState) -> str:
        if state.get("resolved"):
            return "resolved"
        if state.get("abort") or state.get("turn", 0) >= state.get("max_turns", DEFAULT_MAX_TURNS):
            return "abort"
        if state.get("exit_code", 1) == 0:
            return "resolved"
        return "continue"

    # ── nodes ─────────────────────────────────────────────────────────────────

    async def _n_analyze_error(self, state: DebugState) -> dict:
        turn = state.get("turn", 0)
        max_turns = state.get("max_turns", DEFAULT_MAX_TURNS)
        actions_log = list(state.get("actions_log") or [])

        log.info("debug_loop.analyze", stage=state["stage"], turn=turn)

        # Hard limit
        if turn >= max_turns:
            await self.session.send_stream(
                self.agent_name,
                f"\nMax debug turns ({max_turns}) reached for `{state['stage']}`. Aborting.\n",
            )
            return {"abort": True}

        # Stream debug history at the top so user sees what was tried
        if actions_log:
            history_lines = "\n".join(f"  {i+1}. {a}" for i, a in enumerate(actions_log))
            await self.session.send_stream(
                self.agent_name,
                f"\n**Debug history for `{state['stage']}`** (turn {turn + 1}/{max_turns}):\n"
                f"{history_lines}\n\n",
            )

        code_preview = "\n".join((state.get("code") or "").splitlines()[:80])
        actions_log_block = "\n".join(actions_log) if actions_log else "(none yet)"

        user_prompt = DEBUG_ANALYZER_USER_TEMPLATE.format(
            stage=state["stage"],
            code_path=state["code_path"],
            code_preview=code_preview,
            stdout_tail=_tail(state.get("stdout", ""), 800),
            stderr_tail=_tail(state.get("stderr", ""), 1200),
            actions_log_block=actions_log_block,
        )

        try:
            diagnosis = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                system=DEBUG_ANALYZER_SYSTEM,
                user=user_prompt,
                label="debug_loop.analyzer",
            )
        except Exception as exc:
            log.error("debug_loop.analyzer_failed", error=repr(exc))
            diagnosis = f"(GPT analysis failed: {exc})\n\nError tail:\n{_tail(state.get('stderr', ''), 400)}"

        await self.session.send_stream(
            self.agent_name,
            f"\n**GPT diagnosis** (`{state['stage']}`, exit {state.get('exit_code', '?')}):\n"
            f"{diagnosis}\n",
        )
        log.info("debug_loop.diagnosis_done", stage=state["stage"], chars=len(diagnosis))

        history = list(state.get("history") or [])
        history.append({"role": "assistant", "content": f"[diagnosis turn {turn+1}] {diagnosis}"})
        return {"history": history}

    async def _n_ask_user(self, state: DebugState) -> dict:
        log.info("debug_loop.ask_user", stage=state["stage"])
        question = (
            f"How would you like to fix `{state['stage']}`?\n\n"
            "Type your guidance (e.g. `use conda run -n torchenv python`, "
            "`install torch`, `batch size is too large`), "
            "`yes` to accept the GPT suggestion, or `abort` to stop."
        )
        await self.session.send_action(self.agent_name, "ask_user", {"question": question, "kind": "free"})
        answer = await self.session.wait_user_answer(timeout=1800)
        answer_str = (answer or "").strip()

        log.info("debug_loop.user_answered", stage=state["stage"], answer_preview=answer_str[:80])

        if answer_str.lower() in ABORT_WORDS:
            await self.session.send_stream(self.agent_name, "Aborting debug session.\n")
            return {"abort": True}

        history = list(state.get("history") or [])
        history.append({"role": "user", "content": answer_str})
        return {"history": history}

    async def _n_decide_action(self, state: DebugState) -> dict:
        if state.get("abort"):
            return {}

        log.info("debug_loop.decide", stage=state["stage"])
        history = list(state.get("history") or [])
        history_block = "\n".join(
            f"[{h['role']}]: {h['content']}" for h in history
        )
        user_message = next(
            (h["content"] for h in reversed(history) if h["role"] == "user"),
            "(no user message)",
        )

        user_prompt = DEBUG_DECISION_USER_TEMPLATE.format(
            stage=state["stage"],
            workspace=state["workspace"],
            cmd=state.get("cmd", ""),
            history_block=history_block,
            user_message=user_message,
        )

        try:
            action = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.1).structured(
                system=DEBUG_DECISION_SYSTEM,
                user=user_prompt,
                response_model=DebugAction,
                label="debug_loop.decide",
            )
        except Exception as exc:
            log.error("debug_loop.decide_failed", error=repr(exc))
            await self.session.send_stream(
                self.agent_name,
                f"GPT could not decide an action ({exc}). Aborting.\n",
            )
            return {"abort": True}

        log.info(
            "debug_loop.action_decided",
            stage=state["stage"],
            action_type=action.action_type,
            updates_run_cmd=action.updates_run_cmd,
            reasoning=action.reasoning[:120],
        )

        label = {
            "run_cmd": f"run command: `{action.command}`",
            "patch_code": f"patch code: {action.patch_instruction[:80]}",
            "abort": "abort",
        }.get(action.action_type, action.action_type)
        await self.session.send_stream(
            self.agent_name,
            f"\n**GPT action** → {label}\n*Reasoning: {action.reasoning}*\n",
        )

        history.append({"role": "assistant", "content": f"[action] {label}. Reasoning: {action.reasoning}"})
        return {"last_action": action.model_dump(), "history": history}

    async def _n_execute_cmd(self, state: DebugState) -> dict:
        action = state.get("last_action") or {}
        cmd = action.get("command", "").strip()
        updates_run_cmd = bool(action.get("updates_run_cmd"))
        turn = state.get("turn", 0) + 1
        actions_log = list(state.get("actions_log") or [])

        if not cmd:
            await self.session.send_stream(self.agent_name, "No command provided. Skipping.\n")
            log.warning("debug_loop.empty_cmd", stage=state["stage"])
            return {"turn": turn}

        ok, reason = _is_safe_bash(cmd)
        if not ok:
            await self.session.send_stream(self.agent_name, f"Command blocked ({reason}). Aborting.\n")
            log.warning("debug_loop.cmd_blocked", reason=reason, cmd=cmd[:200])
            actions_log.append(f"turn {turn}: run_cmd BLOCKED — {reason}")
            return {"turn": turn, "actions_log": actions_log, "abort": True}

        await self.session.send_stream(self.agent_name, f"\n`$ {cmd}`\n")
        log.info("debug_loop.run_cmd", stage=state["stage"], turn=turn, cmd_preview=cmd[:200])

        result = await self._bash(cmd)
        exit_code = result.get("exit_code", 0)
        stdout_out = _tail(result.get("stdout", ""), 1200)
        stderr_out = _tail(result.get("stderr", ""), 600)

        if stdout_out:
            await self.session.send_stream(self.agent_name, f"```\n{stdout_out}\n```\n")
        if stderr_out and exit_code != 0:
            await self.session.send_stream(self.agent_name, f"```\n{stderr_out}\n```\n")

        outcome = f"exit {exit_code}"
        actions_log.append(f"turn {turn}: run_cmd `{cmd[:80]}` → {outcome}")

        history = list(state.get("history") or [])
        history.append({
            "role": "assistant",
            "content": f"[run_cmd turn {turn}] `{cmd}` exited {exit_code}. stdout: {stdout_out[:200]}",
        })

        updates: dict = {
            "turn": turn,
            "actions_log": actions_log,
            "history": history,
        }

        if updates_run_cmd:
            # This command WAS the stage run — record its result
            updates["cmd"] = cmd
            updates["stdout"] = result.get("stdout", "")
            updates["stderr"] = result.get("stderr", "")
            updates["exit_code"] = exit_code
            if exit_code == 0:
                updates["resolved"] = True
            log.info("debug_loop.cmd_updated_run", stage=state["stage"], exit_code=exit_code)

        await self._save_persist(state["stage"], {**state, **updates})
        return updates

    async def _n_patch_code(self, state: DebugState) -> dict:
        action = state.get("last_action") or {}
        patch_instruction = action.get("patch_instruction", "").strip() or "Fix the error shown in stderr."
        turn = state.get("turn", 0) + 1
        actions_log = list(state.get("actions_log") or [])

        log.info("debug_loop.patch_code", stage=state["stage"], turn=turn, instruction=patch_instruction[:120])
        await self.session.send_stream(
            self.agent_name,
            f"\nPatching `{state['code_path']}` — {patch_instruction}\n",
        )

        user_prompt = DEBUG_PATCHER_USER_TEMPLATE.format(
            stage=state["stage"],
            code_path=state["code_path"],
            patch_instruction=patch_instruction,
            current_code=state.get("code", ""),
            stderr_tail=_tail(state.get("stderr", ""), 1000),
            code_dir=CODE_DIR,
        )

        try:
            fixed_text = await LLM(pick_infra_model(GENERAL_MODEL), temperature=0.2).complete(
                system=DEBUG_PATCHER_SYSTEM.format(code_dir=CODE_DIR),
                user=user_prompt,
                label="debug_loop.patcher",
            )
        except Exception as exc:
            log.error("debug_loop.patcher_failed", error=repr(exc))
            await self.session.send_stream(self.agent_name, f"Patcher LLM failed: {exc}\n")
            actions_log.append(f"turn {turn}: patch_code FAILED — {exc}")
            return {"turn": turn, "actions_log": actions_log}

        new_code = _strip_fences(fixed_text) or state.get("code", "")
        await self._write_file(state["code_path"], new_code)

        preview = "\n".join(new_code.splitlines()[:50])
        await self.session.send_stream(
            self.agent_name,
            f"```python\n{preview}\n{'…' if len(new_code.splitlines()) > 50 else ''}\n```\n",
        )

        actions_log.append(f"turn {turn}: patch_code — {patch_instruction[:60]}")
        history = list(state.get("history") or [])
        history.append({
            "role": "assistant",
            "content": f"[patch_code turn {turn}] Applied: {patch_instruction}",
        })

        updates = {
            "turn": turn,
            "code": new_code,
            "actions_log": actions_log,
            "history": history,
        }
        await self._save_persist(state["stage"], {**state, **updates})
        return updates

    async def _n_run_stage(self, state: DebugState) -> dict:
        cmd = state.get("cmd", "")
        log.info("debug_loop.run_stage", stage=state["stage"], turn=state.get("turn", 0))
        await self.session.send_stream(
            self.agent_name, f"\nRe-running `{state['stage']}`…\n`$ {cmd}`\n"
        )

        result = await self._bash(cmd)
        exit_code = result.get("exit_code", 0)
        stdout_out = _tail(result.get("stdout", ""), 1200)
        stderr_out = _tail(result.get("stderr", ""), 600)

        log.info(
            "debug_loop.stage_result",
            stage=state["stage"],
            exit_code=exit_code,
            stdout_chars=len(result.get("stdout", "")),
            stderr_chars=len(result.get("stderr", "")),
        )

        if stdout_out:
            await self.session.send_stream(self.agent_name, f"```\n{stdout_out}\n```\n")

        if exit_code == 0:
            await self.session.send_stream(
                self.agent_name, f"`{state['stage']}` passed! (exit 0)\n"
            )
            return {
                "stdout": result.get("stdout", ""),
                "stderr": result.get("stderr", ""),
                "exit_code": 0,
                "resolved": True,
            }
        else:
            await self.session.send_stream(
                self.agent_name,
                f"Still failing (exit {exit_code}):\n```\n{stderr_out}\n```\n",
            )
            history = list(state.get("history") or [])
            history.append({
                "role": "assistant",
                "content": (
                    f"[run_stage] exit {exit_code}. "
                    f"stderr: {stderr_out[:300]}"
                ),
            })
            updates = {
                "stdout": result.get("stdout", ""),
                "stderr": result.get("stderr", ""),
                "exit_code": exit_code,
                "history": history,
            }
            await self._save_persist(state["stage"], {**state, **updates})
            return updates

    # ── persistence helpers ───────────────────────────────────────────────────

    async def _save_persist(self, stage: str, state: dict) -> None:
        path = self.PERSIST_PATH_TEMPLATE.format(stage=stage)
        payload = {
            "stage": stage,
            "code": state.get("code", ""),
            "cmd": state.get("cmd", ""),
            "history": state.get("history", []),
            "actions_log": state.get("actions_log", []),
            "turn": state.get("turn", 0),
        }
        try:
            await self._write_file(path, json.dumps(payload, indent=2))
        except Exception as exc:
            log.warning("debug_loop.persist_failed", stage=stage, error=repr(exc))

    async def _load_persist(self, stage: str) -> dict | None:
        path = self.PERSIST_PATH_TEMPLATE.format(stage=stage)
        try:
            raw = await self._read_file(path)
            if not raw or raw.startswith("(file"):
                return None
            data = json.loads(raw)
            if data.get("status") == "resolved":
                return None
            return data
        except Exception:
            return None

    async def _delete_persist(self, stage: str) -> None:
        """Mark the debug persist file as resolved (overwrite with status)."""
        path = self.PERSIST_PATH_TEMPLATE.format(stage=stage)
        try:
            await self._write_file(path, json.dumps({"status": "resolved", "stage": stage}))
        except Exception:
            pass

    # ── session tool wrappers ─────────────────────────────────────────────────

    async def _bash(self, command: str) -> dict:
        import json as _json
        t0 = time.monotonic()
        await self.session.send_action(
            self.agent_name, "bash", {"command": command, "cwd": self.workspace}
        )
        raw = await self.session.wait_observation("bash", timeout=BASH_TIMEOUT_S)
        try:
            parsed = _json.loads(raw)
        except Exception:
            parsed = {"stdout": raw or "", "stderr": "", "exit_code": 0}
        log.info(
            "debug_loop.tool.bash",
            cmd_preview=command[:180],
            exit_code=parsed.get("exit_code", 0),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return parsed

    async def _write_file(self, path: str, content: str) -> str:
        t0 = time.monotonic()
        await self.session.send_action(
            self.agent_name, "write_file", {"path": path, "content": content}
        )
        out = await self.session.wait_observation("write_file", timeout=60)
        log.debug(
            "debug_loop.tool.write_file",
            path=path,
            chars=len(content or ""),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return out

    async def _read_file(self, path: str) -> str:
        t0 = time.monotonic()
        await self.session.send_action(
            self.agent_name, "read_file", {"path": path, "offset": 0, "limit": 32000}
        )
        out = await self.session.wait_observation("read_file", timeout=30)
        log.debug(
            "debug_loop.tool.read_file",
            path=path,
            chars=len(out or ""),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        return out
