"""
agents/openclaude_agent.py — Execution-style agent that delegates the work to
the openclaude CLI running in `-p/--print` (headless) mode.

openclaude is a Claude-Code-compatible coding agent that can be pointed at any
OpenAI-compatible endpoint via `CLAUDE_CODE_USE_OPENAI=1` + `OPENAI_API_KEY`.
Running it in print mode gives us a one-shot, non-interactive pipeline whose
stdout we can stream straight into the NoteWeave sidebar — parallel to the
native ExecutionAgent but backed by openclaude's tool loop (bash, read/write,
grep, etc.) instead of our own LangGraph.

Multi-phase orchestration:
  Phase A.0  — author `.noteweave/plan.md`; user approves / edits / cancels
  Phase A    — generate scripts (codegen only, no execution)
  Phase A.5  — inspect (backend renders file tree + fenced script contents)
  Phase A.7  — pre-run Q&A (openclaude emits QUESTIONS_JSON; backend asks user)
  Phase B    — execute scripts (no rewrites; emits RESULT_JSON per stage)
  Phase B.5  — verify per-stage artifacts against ARTIFACT_REQUIRED_KEYS
  Phase C    — fix + rerun on failure, up to MAX_FIX_RETRIES_PER_STAGE per stage

Mid-run interjections are handled by a background listener that drains the
answer queue. Any message received while no `ask_user` is pending is
classified (runtime_param / code_change / noise) and routed back into the
orchestrator, killing the current subprocess if one is running.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from core.logger import get_logger
from services.agents.types import AgentResult

log = get_logger(__name__)


# Use the latest published CLI when falling back to `npx`.
OPENCLAUDE_NPX_SPEC = "@gitlawb/openclaude@latest"

# Upper bound on a single openclaude subprocess. Applies per phase, not per run.
RUN_TIMEOUT_S = 1800

STDOUT_CHUNK_BYTES = 256
HEARTBEAT_INTERVAL_S = 15

# Workspace conventions — kept in sync with services/agents/execution.py.
CODE_DIR = "experiment"
DATA_DIR = "data"
NOTEWEAVE_DIR = ".noteweave"
PROGRESS_FILE = f"{NOTEWEAVE_DIR}/execution_progress.json"
REPORT_FILE = f"{NOTEWEAVE_DIR}/context_execution.md"
PLAN_FILE = f"{NOTEWEAVE_DIR}/plan.md"

# Caps for embedding `.noteweave/*.md` context into the openclaude prompt.
_MAX_MD_FILE_CHARS = 4000
_MAX_MD_TOTAL_CHARS = 16000
_REPORT_STDOUT_TAIL_CHARS = 8000

# Artifact-verification contract (mirrors execution.py).
STAGES_WITH_CODE = ("process_data", "train", "evaluate")
STAGE_ORDER = ("retrieval", "process_data", "train", "evaluate")
ARTIFACT_REQUIRED_KEYS = ("stage", "status", "metrics", "notes")
ARTIFACT_NUMERIC_STAGES = ("train", "evaluate")
MAX_FIX_RETRIES_PER_STAGE = 3

# Pre-run Q&A / plan approval timeouts.
PRERUN_ANSWER_TIMEOUT_S = 180
PLAN_APPROVAL_TIMEOUT_S = 600

# Stderr tail kept per phase for later fix prompts.
_STDERR_TAIL_CHARS = 1500

# Sentinel returned by `_spawn_openclaude` when the background interjection
# listener kills the subprocess. Distinct from `None` (timeout) and 0 (clean).
KILLED_BY_INTERJECTION = -1

# Listener polling cadence — how often it checks the answer queue for new
# interjections while a phase is running. Short enough to feel responsive,
# long enough to not hammer Redis.
INTERJECTION_POLL_S = 2


class OpenClaudeAgent:
    """Multi-phase orchestrator around `openclaude -p` (headless) subprocesses."""

    name = "openclaude"

    def __init__(self, session) -> None:
        self.session = session
        # Interjection-related state (reset in run()).
        self._pending_interjections: list[str] = []
        self._interjection_event = asyncio.Event()
        self._run_done_event = asyncio.Event()
        self._current_phase: str | None = None
        self._current_proc: asyncio.subprocess.Process | None = None
        self._listener_task: asyncio.Task | None = None
        self._argv: list[str] = []

    # ── public entrypoint ─────────────────────────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        workspace = (self.session.workspace_path or ".").strip() or "."
        user_task = (task or "").strip()
        if not user_task:
            return AgentResult(error="openclaude: empty task.")

        argv = self._build_argv()
        if argv is None:
            msg = (
                "openclaude: neither `openclaude` nor `npx` is on PATH. "
                "Install Node (e.g. `nvm install 20`) or "
                "`npm i -g @gitlawb/openclaude`, then restart the backend."
            )
            log.error("openclaude.unavailable", path=os.environ.get("PATH", "")[:300])
            return AgentResult(error=msg)

        env = os.environ.copy()
        env.setdefault("CLAUDE_CODE_USE_OPENAI", "1")
        if not env.get("OPENAI_API_KEY"):
            return AgentResult(
                error=(
                    "openclaude: OPENAI_API_KEY is not set in the backend env. "
                    "Configure it via backend/.env or the saved user keys."
                )
            )
        env.setdefault("OPENAI_MODEL", env.get("OPENAI_MODEL", "gpt-5.4"))

        ws_path = Path(workspace).resolve()
        _ensure_workspace_dirs(ws_path)
        context_block, ctx_files = _load_noteweave_context(ws_path)
        self._argv = argv

        # Reset per-run interjection state.
        self._pending_interjections = []
        self._interjection_event = asyncio.Event()
        self._run_done_event = asyncio.Event()

        argv_display = " ".join(Path(a).name if "/" in a else a for a in argv)
        intro = (
            f"**Starting openclaude (multi-phase orchestrator)**\n"
            f"- model: `{env['OPENAI_MODEL']}`\n"
            f"- workspace: `{ws_path}`\n"
            f"- argv: `{argv_display} -p <task> --output-format text "
            f"--permission-mode bypassPermissions`\n"
            f"- prepared: `{CODE_DIR}/` (scripts), `{DATA_DIR}/` (datasets)\n"
            f"- user task ({len(user_task)} chars): "
            f"`{user_task[:200]}{'…' if len(user_task) > 200 else ''}`\n"
            f"- .noteweave context files: "
            f"{', '.join(ctx_files) if ctx_files else '(none)'}\n"
            f"- phases: **A.0** plan → **A** generate → **A.5** inspect "
            f"→ **A.7** pre-run Q&A → **B** execute → **B.5** verify → **C** fix\n"
            f"- **tip**: type during the run to interject — it will steer or "
            f"re-plan without losing completed stages.\n\n"
        )
        await self.session.send_stream(self.name, intro)

        log.info(
            "openclaude.start",
            argv=argv,
            workspace=str(ws_path),
            model=env.get("OPENAI_MODEL"),
            user_task_chars=len(user_task),
            user_task_preview=user_task[:200],
            context_files=ctx_files,
            permission_mode="bypassPermissions",
            output_format="text",
            timeout_s=RUN_TIMEOUT_S,
            heartbeat_s=HEARTBEAT_INTERVAL_S,
        )

        # Start the background interjection listener for the entire run.
        self._listener_task = asyncio.create_task(self._run_interjection_listener())

        user_answers: dict[str, str] = {}
        interjection_log: list[dict] = []  # audit trail for progress/report
        t_run = time.monotonic()
        result: AgentResult

        try:
            # ── Phase A.0 — plan authoring + approval gate ────────────────
            plan_outcome = await self._phase_a0_plan(ws_path, env, user_task, context_block)
            if plan_outcome == "cancel":
                result = AgentResult(
                    output={"exit_code": 1, "phase": "A0"},
                    error="user cancelled at plan approval",
                )
                return result
            # refresh context with the approved plan.md so later prompts see it
            context_block, ctx_files = _load_noteweave_context(ws_path)

            # Outer loop lets code-change interjections restart from an earlier
            # phase; runtime_param interjections re-enter at Phase B only.
            resume_at = "A"
            stage_statuses: dict[str, str] = {}
            stage_reasons: dict[str, str] = {}
            inventory: list[dict] = []
            stderr_tail: str = ""

            while resume_at != "DONE":
                if resume_at == "A":
                    exit_a, inventory, stderr_tail = await self._phase_a_generate(
                        ws_path, env, user_task, context_block
                    )
                    if exit_a != 0 and exit_a != KILLED_BY_INTERJECTION:
                        result = AgentResult(
                            output={"exit_code": exit_a, "phase": "A"},
                            error=f"Phase A exited {exit_a}: {stderr_tail[:400]}",
                        )
                        return result
                    if not inventory:
                        result = AgentResult(
                            output={"exit_code": exit_a, "phase": "A"},
                            error=f"Phase A produced no scripts under `{CODE_DIR}/`.",
                        )
                        return result
                    resume_at = "A5"

                elif resume_at == "A5":
                    await self._phase_a5_inspect(ws_path, inventory)
                    resume_at = "A7"

                elif resume_at == "A7":
                    new_answers = await self._phase_a7_prerun(ws_path, env, inventory)
                    user_answers.update(new_answers)
                    resume_at = "B"

                elif resume_at == "B":
                    exit_b, stderr_tail = await self._phase_b_execute(
                        ws_path, env, inventory, user_answers
                    )
                    resume_at = "B5"

                elif resume_at == "B5":
                    stage_statuses, stage_reasons, stderr_tail = await self._phase_b5_verify_and_fix(
                        ws_path, env, inventory, user_answers, stderr_tail
                    )
                    resume_at = "DONE"

                else:
                    log.warning("openclaude.unknown_resume_point", point=resume_at)
                    resume_at = "DONE"

                # Between phases, drain interjections and decide where to go next.
                if self._pending_interjections:
                    next_point, handled = await self._handle_pending_interjections(
                        ws_path, env, inventory, user_answers, interjection_log
                    )
                    if handled and next_point:
                        resume_at = next_point
                        # re-scan inventory after a potential re-plan
                        inventory = _script_inventory(ws_path)

            # ── wrap-up ───────────────────────────────────────────────────
            overall_ok = all(v == "ok" for v in stage_statuses.values()) if stage_statuses else False
            overall_status = "done" if overall_ok else "failed"
            duration_ms = int((time.monotonic() - t_run) * 1000)
            log.info(
                "openclaude.summary",
                stages=stage_statuses,
                duration_ms=duration_ms,
                overall=overall_status,
                interjections=len(interjection_log),
            )
            _persist_progress(
                ws_path,
                overall_status=overall_status,
                task=user_task,
                exit_code=0 if overall_ok else 1,
                error="" if overall_ok else _short_failure(stage_statuses, stage_reasons),
                interjections=interjection_log,
            )
            _persist_report(
                ws_path,
                user_task=user_task,
                stdout_text="",
                stderr_text=stderr_tail,
                exit_code=0 if overall_ok else 1,
                duration_ms=duration_ms,
                stage_statuses=stage_statuses,
                stage_reasons=stage_reasons,
                user_answers=user_answers,
                interjection_log=interjection_log,
            )

            summary_lines = "\n".join(
                f"  • `{s}`: **{stage_statuses.get(s, '?')}**"
                + (f" — {stage_reasons.get(s, '')}" if stage_statuses.get(s) != "ok" else "")
                for s in STAGE_ORDER
            )
            final_inventory = _workspace_inventory(ws_path)
            await self.session.send_stream(
                self.name,
                f"\n### Summary — {overall_status} in {duration_ms / 1000:.1f}s\n"
                f"{summary_lines}\n\n"
                f"**Workspace inventory:**\n{final_inventory}\n"
                + (f"\n**Interjections handled:** {len(interjection_log)}\n" if interjection_log else ""),
            )

            result = AgentResult(
                output={
                    "exit_code": 0 if overall_ok else 1,
                    "stages": stage_statuses,
                    "user_answers": user_answers,
                    "interjections": interjection_log,
                },
                error="" if overall_ok else _short_failure(stage_statuses, stage_reasons),
            )
            return result

        finally:
            # Always stop the listener cleanly.
            self._run_done_event.set()
            if self._listener_task is not None:
                self._listener_task.cancel()
                try:
                    await self._listener_task
                except (asyncio.CancelledError, Exception):
                    pass

    # ── Phase A.0 — plan authoring + approval gate ─────────────────────────

    async def _phase_a0_plan(
        self,
        ws_path: Path,
        env: dict[str, str],
        user_task: str,
        context_block: str,
    ) -> str:
        """Write `.noteweave/plan.md`, render it to the sidebar, and gate on
        user approval. Returns 'approve' or 'cancel'. Loops on 'edit'."""
        await self.session.send_stream(
            self.name, "\n### Phase A.0 — author plan\n"
        )
        plan_path = ws_path / PLAN_FILE
        attempt = 0
        while True:
            attempt += 1
            prompt = _build_plan_prompt(
                workspace=str(ws_path),
                context_block=context_block,
                user_task=user_task,
                existing_plan=(plan_path.read_text(encoding="utf-8", errors="replace")
                               if plan_path.exists() else ""),
            )
            exit_a0, _stdout, stderr_a0, _dur = await self._spawn_openclaude(
                f"A0-plan-{attempt}", prompt, ws_path, env
            )
            if exit_a0 not in (0, KILLED_BY_INTERJECTION):
                tail = (stderr_a0 or "")[-_STDERR_TAIL_CHARS:] or "(no stderr)"
                await self.session.send_stream(
                    self.name,
                    f"\nPhase A.0 exited {exit_a0}. stderr tail:\n```\n{tail}\n```\n"
                    f"_Proceeding without a plan.md._\n",
                )
            plan_text = (
                plan_path.read_text(encoding="utf-8", errors="replace")
                if plan_path.exists() else ""
            )
            if not plan_text.strip():
                await self.session.send_stream(
                    self.name,
                    "\n_openclaude did not write a plan. Asking for approval to proceed anyway._\n",
                )
                plan_text = f"(no plan authored)\n\nuser task: {user_task}"
            log.info(
                "openclaude.plan.authored",
                attempt=attempt,
                chars=len(plan_text),
                path=str(plan_path.relative_to(ws_path)) if plan_path.exists() else PLAN_FILE,
            )
            await self.session.send_stream(
                self.name,
                f"\n**Plan (`{PLAN_FILE}`):**\n\n"
                f"```markdown\n{plan_text[:_MAX_MD_FILE_CHARS]}"
                f"{'…(truncated)' if len(plan_text) > _MAX_MD_FILE_CHARS else ''}\n```\n",
            )

            decision = await self._ask_plan_decision()
            log.info("openclaude.plan.user_decision", decision=decision, attempt=attempt)
            if decision == "approve":
                return "approve"
            if decision == "cancel":
                return "cancel"
            # "edit": ask the user to paste a replacement plan
            await self.session.send_action(
                self.name,
                "ask_user",
                {
                    "question": "Paste your revised plan (markdown). It will overwrite `.noteweave/plan.md`.",
                    "kind": "free",
                },
            )
            try:
                replacement = await self.session.wait_user_answer(
                    timeout=PLAN_APPROVAL_TIMEOUT_S
                )
            except Exception as exc:
                log.warning("openclaude.plan.edit.wait_failed", error=repr(exc))
                replacement = ""
            replacement = (replacement or "").strip()
            if replacement:
                try:
                    plan_path.parent.mkdir(parents=True, exist_ok=True)
                    plan_path.write_text(replacement, encoding="utf-8")
                    await self.session.send_stream(
                        self.name,
                        f"\n_plan.md overwritten with your edit "
                        f"({len(replacement)} chars)._\n",
                    )
                except Exception as exc:
                    log.warning("openclaude.plan.edit.write_failed", error=repr(exc))
                    await self.session.send_stream(
                        self.name,
                        f"\n_failed to write plan.md: {exc!r}. Keeping previous plan._\n",
                    )
            # loop and re-ask with the (possibly) edited plan

    async def _ask_plan_decision(self) -> str:
        await self.session.send_action(
            self.name,
            "ask_user",
            {
                "question": "Proceed with this plan?\n\nReply **approve** to continue, **edit** to paste a revised plan, or **cancel** to abort.",
                "kind": "free",
                "options": ["approve", "edit", "cancel"],
            },
        )
        try:
            reply = await self.session.wait_user_answer(timeout=PLAN_APPROVAL_TIMEOUT_S)
        except Exception as exc:
            log.warning("openclaude.plan.wait_failed", error=repr(exc))
            reply = ""
        answer = (reply or "").strip().lower()
        if answer in ("cancel", "abort", "stop", "no"):
            return "cancel"
        if answer in ("edit", "revise", "change"):
            return "edit"
        return "approve"

    # ── Phase A — generate scripts ─────────────────────────────────────────

    async def _phase_a_generate(
        self,
        ws_path: Path,
        env: dict[str, str],
        user_task: str,
        context_block: str,
    ) -> tuple[int | None, list[dict], str]:
        await self.session.send_stream(
            self.name, "\n### Phase A — generate scripts\n"
        )
        gen_prompt = _build_generation_prompt(
            workspace=str(ws_path),
            context_block=context_block,
            user_task=user_task,
        )
        exit_a, _stdout_a, stderr_a, _dur_a = await self._spawn_openclaude(
            "A-generate", gen_prompt, ws_path, env
        )
        inventory = _script_inventory(ws_path)
        log.info(
            "openclaude.inventory",
            phase="A",
            scripts=[s["path"] for s in inventory],
            total=len(inventory),
        )
        return exit_a, inventory, (stderr_a or "")[-_STDERR_TAIL_CHARS:]

    # ── Phase A.5 — inspect ─────────────────────────────────────────────────

    async def _phase_a5_inspect(self, ws_path: Path, inventory: list[dict]) -> None:
        await self.session.send_stream(
            self.name,
            "\n### Phase A.5 — inspect\n" + _render_inspect_banner(ws_path, inventory),
        )

    # ── Phase A.7 — pre-run Q&A ────────────────────────────────────────────

    async def _phase_a7_prerun(
        self, ws_path: Path, env: dict[str, str], inventory: list[dict]
    ) -> dict[str, str]:
        await self.session.send_stream(
            self.name, "\n### Phase A.7 — pre-run Q&A\n"
        )
        prerun_prompt = _build_prerun_questions_prompt(
            workspace=str(ws_path), inventory=inventory
        )
        exit_a7, stdout_a7, _stderr_a7, _dur_a7 = await self._spawn_openclaude(
            "A7-prerun", prerun_prompt, ws_path, env
        )
        questions = _parse_questions(stdout_a7) if exit_a7 == 0 else []
        log.info(
            "openclaude.prerun.questions",
            phase="A7",
            count=len(questions),
            exit_code=exit_a7,
        )
        answers = await self._collect_answers(questions)
        log.info("openclaude.prerun.answers", phase="A7", keys=list(answers.keys()))
        if not questions:
            await self.session.send_stream(
                self.name,
                "_no runtime questions flagged — proceeding to execute._\n",
            )
        return answers

    # ── Phase B — execute scripts ──────────────────────────────────────────

    async def _phase_b_execute(
        self,
        ws_path: Path,
        env: dict[str, str],
        inventory: list[dict],
        user_answers: dict[str, str],
    ) -> tuple[int | None, str]:
        await self.session.send_stream(
            self.name, "\n### Phase B — execute scripts\n"
        )
        exec_prompt = _build_execution_prompt(
            workspace=str(ws_path),
            inventory=inventory,
            user_answers=user_answers,
        )
        exit_b, _stdout_b, stderr_b, _dur_b = await self._spawn_openclaude(
            "B-execute", exec_prompt, ws_path, env
        )
        return exit_b, (stderr_b or "")[-_STDERR_TAIL_CHARS:]

    # ── Phase B.5 verify + Phase C fix ─────────────────────────────────────

    async def _phase_b5_verify_and_fix(
        self,
        ws_path: Path,
        env: dict[str, str],
        inventory: list[dict],
        user_answers: dict[str, str],
        initial_stderr_tail: str,
    ) -> tuple[dict[str, str], dict[str, str], str]:
        stage_statuses: dict[str, str] = {}
        stage_reasons: dict[str, str] = {}
        stderr_tail = initial_stderr_tail
        for stage in STAGE_ORDER:
            ok, reason = _verify_stage_artifact(ws_path, stage)
            log.info("openclaude.verify", stage=stage, ok=ok, reason=reason)
            if ok:
                stage_statuses[stage] = "ok"
                stage_reasons[stage] = reason
                continue

            fixed = False
            last_reason = reason
            for attempt in range(1, MAX_FIX_RETRIES_PER_STAGE + 1):
                log.info("openclaude.fix.retry", stage=stage, attempt=attempt)
                await self.session.send_stream(
                    self.name,
                    f"\n### Phase C — fix `{stage}` "
                    f"(attempt {attempt}/{MAX_FIX_RETRIES_PER_STAGE})\n"
                    f"_verify failed: {last_reason}_\n",
                )
                script_path = _stage_script_path(inventory, stage)
                fix_prompt = _build_fix_prompt(
                    workspace=str(ws_path),
                    stage=stage,
                    script_path=script_path,
                    stderr_tail=stderr_tail,
                    schema_reason=last_reason,
                    user_answers=user_answers,
                )
                _exit_c, _stdout_c, stderr_c, _dur_c = await self._spawn_openclaude(
                    f"C-fix-{stage}-{attempt}", fix_prompt, ws_path, env
                )
                stderr_tail = (stderr_c or stderr_tail)[-_STDERR_TAIL_CHARS:]
                ok, last_reason = _verify_stage_artifact(ws_path, stage)
                log.info(
                    "openclaude.verify", stage=stage, ok=ok, reason=last_reason, attempt=attempt
                )
                if ok:
                    fixed = True
                    break
                # An interjection during a fix attempt breaks out of Phase C
                # early so the orchestrator can re-plan or re-inject runtime
                # params before another attempt.
                if self._pending_interjections:
                    break

            stage_statuses[stage] = "ok" if fixed else "error"
            stage_reasons[stage] = last_reason
            if self._pending_interjections:
                break
        return stage_statuses, stage_reasons, stderr_tail

    # ── interjection listener ──────────────────────────────────────────────

    async def _run_interjection_listener(self) -> None:
        """Background task that polls the answer queue for mid-run user
        messages. Runs for the entire lifetime of `run()`.

        Behavior per tick:
          - If `ask_user` is pending, back off: the answer is for
            `wait_user_answer()`, not us.
          - Otherwise peek the queue with a short timeout. If something shows
            up AND ask_user is still not pending, treat it as an interjection:
            queue it, set the event, terminate the running subprocess (if
            any) so the orchestrator can react at the next boundary.
          - Race-resolution: if ask_user becomes pending between the "not
            pending" check and the drain, push the drained item back with
            `push_user_answer` so `wait_user_answer` receives it.
        """
        try:
            while not self._run_done_event.is_set():
                try:
                    if self.session.is_ask_user_pending():
                        await asyncio.sleep(INTERJECTION_POLL_S)
                        continue
                    msg = await self.session.peek_user_answer(
                        timeout=INTERJECTION_POLL_S
                    )
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    log.warning("openclaude.listener.peek_failed", error=repr(exc))
                    await asyncio.sleep(INTERJECTION_POLL_S)
                    continue
                if not msg:
                    continue
                # Race: an ask_user may have been posted between the check and
                # the drain. Put the item back where wait_user_answer can see it.
                if self.session.is_ask_user_pending():
                    try:
                        await self.session.push_user_answer(msg)
                    except Exception as exc:
                        log.warning("openclaude.listener.pushback_failed", error=repr(exc))
                    continue

                log.info(
                    "openclaude.interjection.received",
                    chars=len(msg),
                    preview=msg[:120],
                    current_phase=self._current_phase,
                )
                self._pending_interjections.append(msg)
                self._interjection_event.set()
                await self.session.send_stream(
                    self.name,
                    f"\n⎆ _interjection received while in `{self._current_phase or 'idle'}` — classifying at next boundary._\n",
                )
                proc = self._current_proc
                if proc is not None and proc.returncode is None:
                    log.info(
                        "openclaude.phase.killed_by_interjection",
                        phase=self._current_phase,
                        pid=proc.pid,
                    )
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                    except Exception as exc:
                        log.warning(
                            "openclaude.listener.terminate_failed", error=repr(exc)
                        )
        except asyncio.CancelledError:
            return

    # ── interjection handling (classify + route) ───────────────────────────

    async def _handle_pending_interjections(
        self,
        ws_path: Path,
        env: dict[str, str],
        inventory: list[dict],
        user_answers: dict[str, str],
        audit_log: list[dict],
    ) -> tuple[str | None, bool]:
        """Drain self._pending_interjections, classify each, and return
        `(next_resume_point, handled)`. The most disruptive verdict wins:
        code_change > runtime_param > noise.
        """
        if not self._pending_interjections:
            return None, False

        batch = list(self._pending_interjections)
        self._pending_interjections.clear()
        self._interjection_event.clear()

        next_point: str | None = None
        handled = False
        for msg in batch:
            verdict = await self._classify_interjection(
                ws_path, env, msg, inventory, user_answers
            )
            audit_log.append(
                {
                    "message": msg[:500],
                    "kind": verdict.get("kind"),
                    "reason": verdict.get("reason"),
                    "at": time.time(),
                }
            )
            log.info(
                "openclaude.interjection.classified",
                kind=verdict.get("kind"),
                reason=(verdict.get("reason") or "")[:200],
            )
            kind = verdict.get("kind", "noise")

            if kind == "noise":
                await self.session.send_stream(
                    self.name,
                    f"\n_⎆ noted: '{msg[:120]}' — treated as noise, no change._\n",
                )
                handled = True
                continue

            if kind == "runtime_param":
                key = (verdict.get("key") or "interject_param").strip()
                value = str(verdict.get("value") or msg).strip()
                user_answers[key] = value
                await self.session.send_stream(
                    self.name,
                    f"\n_⎆ runtime param applied: `{key}` = `{value}`. "
                    f"Re-entering Phase B with updated config._\n",
                )
                # Invalidate stages after the first that needs the new param —
                # conservative default: re-run all stages with code, keep
                # retrieval (which rarely depends on user params).
                _invalidate_stages(ws_path, STAGES_WITH_CODE)
                next_point = "B"
                handled = True
                continue

            if kind == "code_change":
                await self.session.send_stream(
                    self.name,
                    f"\n_⟳ re-planning due to: '{msg[:120]}'_\n",
                )
                changed_stages = await self._replan_and_regen(
                    ws_path, env, msg, inventory, user_answers
                )
                _invalidate_stages(ws_path, changed_stages)
                next_point = "A5"
                handled = True
                continue

            # Unknown kind — fall through as noise.
            handled = True

        return next_point, handled

    async def _classify_interjection(
        self,
        ws_path: Path,
        env: dict[str, str],
        msg: str,
        inventory: list[dict],
        user_answers: dict[str, str],
    ) -> dict:
        plan_text = ""
        plan_path = ws_path / PLAN_FILE
        if plan_path.exists():
            try:
                plan_text = plan_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                plan_text = ""
        prompt = _build_classify_prompt(
            plan_text=plan_text,
            inventory=inventory,
            user_answers=user_answers,
            msg=msg,
        )
        exit_code, stdout, _stderr, _dur = await self._spawn_openclaude(
            "classify", prompt, ws_path, env
        )
        if exit_code != 0:
            log.warning(
                "openclaude.classify.nonzero_exit",
                exit_code=exit_code,
                stdout_preview=stdout[:200],
            )
        return _parse_classify(stdout)

    async def _replan_and_regen(
        self,
        ws_path: Path,
        env: dict[str, str],
        msg: str,
        inventory: list[dict],
        user_answers: dict[str, str],
    ) -> list[str]:
        """Ask openclaude to revise plan.md + the minimum set of scripts.
        Returns the list of stages whose script SHA changed (caller should
        delete results_<stage>.json for those)."""
        prior_shas = {
            Path(i["path"]).stem: i["sha"] for i in inventory
        }
        plan_path = ws_path / PLAN_FILE
        plan_text = (
            plan_path.read_text(encoding="utf-8", errors="replace")
            if plan_path.exists() else ""
        )
        completed = [
            s for s in STAGE_ORDER
            if _verify_stage_artifact(ws_path, s)[0]
        ]
        prompt = _build_replan_prompt(
            workspace=str(ws_path),
            plan_text=plan_text,
            inventory=inventory,
            user_answers=user_answers,
            msg=msg,
            completed_stages=completed,
        )
        log.info(
            "openclaude.replan.started",
            msg_preview=msg[:200],
            completed_stages=completed,
        )
        exit_code, _stdout, _stderr, dur = await self._spawn_openclaude(
            "replan", prompt, ws_path, env
        )
        new_inventory = _script_inventory(ws_path)
        new_shas = {Path(i["path"]).stem: i["sha"] for i in new_inventory}
        changed = []
        for stage in STAGES_WITH_CODE:
            if prior_shas.get(stage) != new_shas.get(stage):
                changed.append(stage)
        log.info(
            "openclaude.replan.finished",
            exit_code=exit_code,
            duration_ms=dur,
            changed_stages=changed,
        )
        await self.session.send_stream(
            self.name,
            f"\n**Re-plan:** updated scripts: "
            f"{', '.join(f'`{s}`' for s in changed) if changed else '(none — plan changed but scripts unchanged)'}\n",
        )
        return changed

    # ── subprocess mechanics ───────────────────────────────────────────────

    def _build_argv(self) -> list[str] | None:
        direct = shutil.which("openclaude")
        if direct:
            return [direct]
        npx = shutil.which("npx")
        if npx:
            return [npx, "-y", OPENCLAUDE_NPX_SPEC]
        return None

    async def _spawn_openclaude(
        self,
        phase_label: str,
        prompt: str,
        ws_path: Path,
        env: dict[str, str],
    ) -> tuple[int | None, str, str, int]:
        """Run one `openclaude -p` subprocess with stdout streaming, heartbeat,
        and stderr capture. Publishes `self._current_proc` so the interjection
        listener can terminate it; on termination returns exit code
        `KILLED_BY_INTERJECTION`. Returns
        `(exit_code, stdout_text, stderr_text, duration_ms)`.
        """
        argv = self._argv
        log.info(
            "openclaude.phase.start",
            phase=phase_label,
            prompt_chars=len(prompt),
            heartbeat_s=HEARTBEAT_INTERVAL_S,
            timeout_s=RUN_TIMEOUT_S,
        )
        t0 = time.monotonic()
        self._current_phase = phase_label
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                "-p",
                prompt,
                "--output-format",
                "text",
                "--permission-mode",
                "bypassPermissions",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(ws_path),
                env=env,
            )
        except FileNotFoundError as exc:
            log.error("openclaude.spawn_failed", phase=phase_label, error=repr(exc))
            self._current_phase = None
            return None, "", f"spawn failed: {exc!r}", 0

        self._current_proc = proc
        stdout_task = asyncio.create_task(self._pump_stdout(proc.stdout, phase_label))
        stderr_task = asyncio.create_task(self._drain(proc.stderr))
        heartbeat_task = asyncio.create_task(
            self._heartbeat(proc, ws_path, t0, phase_label)
        )

        killed_by_interjection = False
        try:
            exit_code: int | None = await asyncio.wait_for(
                proc.wait(), timeout=RUN_TIMEOUT_S
            )
        except asyncio.TimeoutError:
            log.warning(
                "openclaude.timeout", phase=phase_label, seconds=RUN_TIMEOUT_S
            )
            proc.kill()
            await proc.wait()
            exit_code = None

        if self._interjection_event.is_set() and exit_code not in (0,):
            # Listener flagged an interjection AND the subprocess didn't exit
            # cleanly — treat it as killed by interjection so the orchestrator
            # knows to process pending interjections before continuing.
            killed_by_interjection = True

        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        stdout_chunks = await stdout_task
        stderr_text = await stderr_task
        stdout_text = "".join(stdout_chunks)
        duration_ms = int((time.monotonic() - t0) * 1000)
        self._current_proc = None
        self._current_phase = None
        final_exit_code = (
            KILLED_BY_INTERJECTION if killed_by_interjection else exit_code
        )
        log.info(
            "openclaude.phase.end",
            phase=phase_label,
            exit_code=final_exit_code,
            duration_ms=duration_ms,
            stdout_chars=len(stdout_text),
            stderr_chars=len(stderr_text),
            killed_by_interjection=killed_by_interjection,
        )
        return final_exit_code, stdout_text, stderr_text, duration_ms

    async def _pump_stdout(
        self, stream: asyncio.StreamReader | None, phase_label: str
    ) -> list[str]:
        chunks: list[str] = []
        if stream is None:
            return chunks
        first_chunk_logged = False
        total_bytes = 0
        try:
            while True:
                data = await stream.read(STDOUT_CHUNK_BYTES)
                if not data:
                    break
                text = data.decode("utf-8", errors="replace")
                chunks.append(text)
                total_bytes += len(data)
                if not first_chunk_logged:
                    log.info(
                        "openclaude.stdout.first_chunk",
                        phase=phase_label,
                        bytes=len(data),
                        preview=text[:200],
                    )
                    first_chunk_logged = True
                try:
                    await self.session.send_stream(self.name, text)
                except Exception as exc:
                    log.warning(
                        "openclaude.stream_send_failed",
                        phase=phase_label,
                        error=repr(exc),
                    )
        except asyncio.CancelledError:
            pass
        log.info(
            "openclaude.stdout.drained",
            phase=phase_label,
            total_bytes=total_bytes,
            chunks=len(chunks),
        )
        return chunks

    async def _drain(self, stream: asyncio.StreamReader | None) -> str:
        if stream is None:
            return ""
        try:
            data = await stream.read()
        except asyncio.CancelledError:
            return ""
        return data.decode("utf-8", errors="replace") if data else ""

    async def _heartbeat(
        self,
        proc: asyncio.subprocess.Process,
        ws_path: Path,
        t0: float,
        phase_label: str,
    ) -> None:
        seen = _snapshot_watch_paths(ws_path)
        tick = 0
        try:
            while proc.returncode is None:
                await asyncio.sleep(HEARTBEAT_INTERVAL_S)
                if proc.returncode is not None:
                    break
                tick += 1
                current = _snapshot_watch_paths(ws_path)
                new_files = sorted(current - seen)
                seen = current
                elapsed_s = time.monotonic() - t0
                log.info(
                    "openclaude.heartbeat",
                    phase=phase_label,
                    tick=tick,
                    elapsed_s=round(elapsed_s, 1),
                    pid=proc.pid,
                    new_files=new_files[:20],
                    new_file_count=len(new_files),
                    total_files=len(current),
                )
                if new_files:
                    lines = "\n".join(f"  • `{p}`" for p in new_files[:10])
                    extra = (
                        f"\n  • … and {len(new_files) - 10} more"
                        if len(new_files) > 10
                        else ""
                    )
                    msg = (
                        f"\n_⏱ [{phase_label}] {elapsed_s:.0f}s — "
                        f"{len(new_files)} new file(s):_\n{lines}{extra}\n"
                    )
                else:
                    msg = (
                        f"\n_⏱ [{phase_label}] {elapsed_s:.0f}s — still "
                        f"working (no new files yet)._\n"
                    )
                try:
                    await self.session.send_stream(self.name, msg)
                except Exception as exc:
                    log.warning(
                        "openclaude.heartbeat.send_failed",
                        phase=phase_label,
                        error=repr(exc),
                    )
        except asyncio.CancelledError:
            log.info(
                "openclaude.heartbeat.cancelled", phase=phase_label, ticks=tick
            )
            return

    async def _collect_answers(self, questions: list[dict]) -> dict[str, str]:
        answers: dict[str, str] = {}
        for q in questions:
            question_text = str(q.get("question") or "").strip()
            if not question_text:
                continue
            header = (q.get("header") or question_text[:40]).strip() or question_text[:40]
            default = q.get("default")
            options = q.get("options") or None

            payload: dict = {"question": question_text, "kind": "free"}
            if default:
                payload["default"] = default
            if options:
                payload["options"] = options
            try:
                await self.session.send_action(self.name, "ask_user", payload)
            except Exception as exc:
                log.warning("openclaude.prerun.send_failed", error=repr(exc))
                answers[header] = str(default or "")
                continue

            try:
                reply = await self.session.wait_user_answer(
                    timeout=PRERUN_ANSWER_TIMEOUT_S
                )
            except Exception as exc:
                log.warning("openclaude.prerun.wait_failed", error=repr(exc))
                reply = None

            answer = (reply or "").strip() or str(default or "")
            answers[header] = answer
        return answers


# ── module-level helpers ────────────────────────────────────────────────────


def _strip_execution_report_stdout(filename: str, body: str) -> str:
    if filename != "context_execution.md":
        return body
    cut_markers = ("## openclaude stdout (tail)", "## stderr tail")
    for marker in cut_markers:
        idx = body.find(marker)
        if idx != -1:
            body = body[:idx].rstrip()
    return body


def _snapshot_watch_paths(workspace: Path) -> set[str]:
    seen: set[str] = set()
    for sub in (CODE_DIR, DATA_DIR):
        root = workspace / sub
        if not root.is_dir():
            continue
        try:
            for p in root.rglob("*"):
                if p.is_file():
                    try:
                        seen.add(str(p.relative_to(workspace)))
                    except ValueError:
                        seen.add(str(p))
        except Exception as exc:
            log.warning("openclaude.watch.scan_failed", dir=sub, error=repr(exc))
    return seen


def _workspace_inventory(workspace: Path) -> str:
    lines: list[str] = []
    for sub in (CODE_DIR, DATA_DIR):
        root = workspace / sub
        if not root.is_dir():
            lines.append(f"  • `{sub}/` (missing)")
            continue
        try:
            files = sorted(
                p.relative_to(workspace)
                for p in root.rglob("*")
                if p.is_file()
            )
        except Exception as exc:
            log.warning("openclaude.inventory.scan_failed", dir=sub, error=repr(exc))
            continue
        if not files:
            lines.append(f"  • `{sub}/` (empty)")
            continue
        lines.append(f"  • `{sub}/` ({len(files)} file{'s' if len(files) != 1 else ''}):")
        for f in files[:15]:
            lines.append(f"    - `{f}`")
        if len(files) > 15:
            lines.append(f"    - …and {len(files) - 15} more")
    return "\n".join(lines) if lines else "  (no files)"


def _ensure_workspace_dirs(workspace: Path) -> None:
    for sub in (CODE_DIR, DATA_DIR, NOTEWEAVE_DIR):
        try:
            (workspace / sub).mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            log.warning("openclaude.mkdir_failed", dir=sub, error=repr(exc))


def _load_noteweave_context(workspace: Path) -> tuple[str, list[str]]:
    nw_dir = workspace / NOTEWEAVE_DIR
    if not nw_dir.is_dir():
        return "(no .noteweave directory — fresh workspace)", []

    try:
        md_files = sorted(p.name for p in nw_dir.glob("*.md") if p.is_file())
    except Exception as exc:
        log.warning("openclaude.context.listdir_failed", error=repr(exc))
        return "(could not list .noteweave/*.md)", []

    if "plan.md" in md_files:
        md_files = ["plan.md"] + [n for n in md_files if n != "plan.md"]

    parts: list[str] = []
    included: list[str] = []
    total = 0
    for name in md_files:
        try:
            content = (nw_dir / name).read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            log.warning("openclaude.context.read_failed", file=name, error=repr(exc))
            continue
        if not content.strip():
            continue
        snippet = _strip_execution_report_stdout(name, content.strip())
        if not snippet:
            continue
        if len(snippet) > _MAX_MD_FILE_CHARS:
            snippet = snippet[:_MAX_MD_FILE_CHARS] + "\n…(truncated)"
        if total + len(snippet) > _MAX_MD_TOTAL_CHARS:
            break
        parts.append(f"### .noteweave/{name}\n{snippet}")
        included.append(name)
        total += len(snippet)

    if not parts:
        return "(no prior .noteweave/*.md content)", []
    return "\n\n".join(parts), included


# ── inventory + inspect banner ──────────────────────────────────────────────


def _script_inventory(workspace: Path) -> list[dict]:
    root = workspace / CODE_DIR
    if not root.is_dir():
        return []
    items: list[dict] = []
    try:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            if p.suffix not in (".py", ".sh") and p.name != "run_all.sh":
                continue
            try:
                raw = p.read_bytes()
            except Exception as exc:
                log.warning("openclaude.inventory.read_failed", path=str(p), error=repr(exc))
                continue
            items.append(
                {
                    "path": str(p.relative_to(workspace)),
                    "size": len(raw),
                    "sha": hashlib.sha256(raw).hexdigest()[:8],
                }
            )
    except Exception as exc:
        log.warning("openclaude.inventory.scan_failed", error=repr(exc))
    return items


def _render_inspect_banner(workspace: Path, inventory: list[dict]) -> str:
    lines: list[str] = ["**Generated scripts:**"]
    tree = _workspace_inventory(workspace)
    lines.append(tree)
    lines.append("")
    for item in inventory:
        rel = item["path"]
        try:
            body = (workspace / rel).read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            log.warning("openclaude.inspect.read_failed", path=rel, error=repr(exc))
            continue
        if len(body) > _MAX_MD_FILE_CHARS:
            body = body[:_MAX_MD_FILE_CHARS] + "\n…(truncated)"
        lang = "bash" if rel.endswith(".sh") else "python"
        lines.append(
            f"**`{rel}`** — {item['size']} bytes, sha `{item['sha']}`\n"
            f"```{lang}\n{body}\n```"
        )
    lines.append("")
    lines.append("**Planned run commands (Phase B):**")
    for stage in STAGES_WITH_CODE:
        lines.append(f"  • `{_render_run_command(stage)}`")
    if any(i["path"].endswith("run_all.sh") for i in inventory):
        lines.append(f"  • (or) `bash {CODE_DIR}/run_all.sh`")
    return "\n".join(lines) + "\n"


def _render_run_command(stage: str) -> str:
    return f"python {CODE_DIR}/{stage}.py"


def _stage_script_path(inventory: list[dict], stage: str) -> str:
    for item in inventory:
        rel = item["path"]
        base = Path(rel).stem
        if base == stage:
            return rel
    return f"{CODE_DIR}/{stage}.py"


def _invalidate_stages(workspace: Path, stages: list[str] | tuple[str, ...]) -> list[str]:
    """Delete `experiment/results_<stage>.json` (and `results.json` when
    `evaluate` is in the list) so `_verify_stage_artifact` reports them as
    missing and Phase B re-runs them. Returns the list of stages actually
    invalidated (files that existed and were deleted)."""
    invalidated: list[str] = []
    ws = Path(workspace)
    for stage in stages:
        p = ws / CODE_DIR / f"results_{stage}.json"
        if p.exists():
            try:
                p.unlink()
                invalidated.append(stage)
            except Exception as exc:
                log.warning(
                    "openclaude.invalidate.unlink_failed", stage=stage, error=repr(exc)
                )
        if stage == "evaluate":
            canon = ws / CODE_DIR / "results.json"
            if canon.exists():
                try:
                    canon.unlink()
                except Exception as exc:
                    log.warning(
                        "openclaude.invalidate.canonical_failed", error=repr(exc)
                    )
    log.info("openclaude.invalidated", stages=invalidated)
    return invalidated


# ── prompt builders ─────────────────────────────────────────────────────────


def _format_inventory_for_prompt(inventory: list[dict]) -> str:
    if not inventory:
        return "(no scripts found)"
    return "\n".join(
        f"- `{i['path']}` ({i['size']} bytes, sha {i['sha']})" for i in inventory
    )


def _format_user_answers(user_answers: dict[str, str]) -> str:
    if not user_answers:
        return "(none — proceed with sensible defaults)"
    return "\n".join(f"- **{k}**: {v}" for k, v in user_answers.items() if v)


def _build_plan_prompt(
    *,
    workspace: str,
    context_block: str,
    user_task: str,
    existing_plan: str,
) -> str:
    """Phase A.0 — write .noteweave/plan.md only. No code, no execution."""
    existing_block = (
        f"\n### Current `{PLAN_FILE}` (to revise)\n```markdown\n"
        f"{existing_plan[:_MAX_MD_FILE_CHARS]}\n```\n"
        if existing_plan.strip() else ""
    )
    return f"""You are running in NoteWeave, **Phase A.0 (plan authoring only)**.

## Execution authority (headless, pre-approved)
- `--permission-mode bypassPermissions`. Do NOT ask the user. Pick sensible defaults and document them in the plan.
- Do NOT write any script, do NOT download data, do NOT run pip install. Only write `{PLAN_FILE}`.

## Your job
Write `{PLAN_FILE}` describing the blueprint for this run. The user will review it and approve/edit/cancel before any code is generated. Use this exact template:

```markdown
# Plan — <short title>
## Task
<one-paragraph restatement of the user's task>
## Stages
- **retrieval**: <source, size, expected files in {DATA_DIR}/>
- **process_data**: <splits, features, caching strategy>
- **train**: <model architecture, hyperparameters, expected runtime>
- **evaluate**: <metrics, primary metric, held-out split>
## Runtime assumptions
- Python env / interpreter: <default `python3`, or conda env if clearly implied>
- GPU / CPU: <default CPU unless task requires GPU>
- Packages to install at runtime: <list>
## Risks / open questions
- <things that might need user clarification — they will surface in Phase A.7>
```

## Workspace
- cwd: `{workspace}`
- `{CODE_DIR}/` — will hold generated scripts (Phase A).
- `{DATA_DIR}/` — will hold datasets (Phase B).
- `{NOTEWEAVE_DIR}/` — this is where `{PLAN_FILE}` goes.

## Prior context from .noteweave/
{context_block}
{existing_block}
---

## User task
{user_task}

Write `{PLAN_FILE}` and exit. Do not write anything else.
"""


def _build_generation_prompt(
    *, workspace: str, context_block: str, user_task: str
) -> str:
    return f"""You are running inside the NoteWeave execution pipeline, **Phase A (code generation only)**.

## Execution authority (headless, pre-approved)
- You are running in HEADLESS `-p` mode with `--permission-mode bypassPermissions`. All tool use is pre-authorized.
- There is NO human in the loop. DO NOT ask for approval, confirmation, or clarification. Pick sensible defaults.

## Your job in this phase
Write every stage script under `{CODE_DIR}/` plus `{CODE_DIR}/run_all.sh`. **Do NOT execute any of them. Do NOT download data. Do NOT run pip install.** Another subprocess will execute them after the user reviews them. Exit as soon as every script file exists.

## Workspace layout (directories are already created for you)
- cwd: `{workspace}`
- `{CODE_DIR}/` — put EVERY generated Python script here, one per stage. Runnable via `python {CODE_DIR}/<stage>.py` from cwd.
- `{DATA_DIR}/` — all downloaded / prepared datasets will live here (Phase B will populate this; do not touch it now).
- `{NOTEWEAVE_DIR}/` — reserved for NoteWeave metadata. Do not write here.

## Stage scripts to produce (in this order)
1. **retrieval** — `{CODE_DIR}/retrieval.py` — at Phase B, downloads the dataset into `{DATA_DIR}/`. Prefer `torchvision.datasets.*`, `datasets.load_dataset(..., cache_dir="{DATA_DIR}")`, `sklearn.datasets.fetch_*`, or `urllib.request` with a fallback mirror.
2. **process_data** — `{CODE_DIR}/process_data.py` — clean / split / cache features under `{DATA_DIR}/`.
3. **train** — `{CODE_DIR}/train.py` — train the model; save checkpoints / logs under `{CODE_DIR}/`.
4. **evaluate** — `{CODE_DIR}/evaluate.py` — load the trained artifact and compute final metrics on the held-out split.
5. **run_all** — `{CODE_DIR}/run_all.sh` — `set -euo pipefail`, cd into cwd, run the four stages in order.

## Artifact contract (baked into every stage script)
Every stage script must, on success, write `{CODE_DIR}/results_<stage>.json` with keys:
- `stage` (string), `status` ("ok" or "error"),
- `metrics` (object; for train/evaluate this MUST have at least one numeric value — accuracy, loss, f1, etc.),
- `notes` (string).

The **evaluate** script must ALSO write canonical `{CODE_DIR}/results.json` containing the numeric primary metric, `metric_name`, `epochs` (if known), and `figures` (list).

Every stage script must print a line starting with `RESULT_JSON: ` followed by the one-line JSON after writing the file.

## Rules for the scripts you write
- Fully non-interactive. Never call `input()`.
- `os.makedirs(..., exist_ok=True)` for any subdirectories.
- Wrap the main body in `try/except`; on exception write `results_<stage>.json` with `status: "error"` and the exception in `notes`, then re-raise.
- No hard-coded credentials. No `sudo`. No `rm -rf`.
- Keep dependencies conventional (numpy, pandas, scikit-learn, torch, torchvision, datasets, matplotlib).

## Prior context from .noteweave/
{context_block}

---

## User task
{user_task}

Now write the scripts. Exit when `{CODE_DIR}/retrieval.py`, `{CODE_DIR}/process_data.py`, `{CODE_DIR}/train.py`, `{CODE_DIR}/evaluate.py`, and `{CODE_DIR}/run_all.sh` all exist.
"""


def _build_prerun_questions_prompt(
    *, workspace: str, inventory: list[dict]
) -> str:
    inv = _format_inventory_for_prompt(inventory)
    return f"""You are running in NoteWeave, **Phase A.7 (pre-run Q&A extraction)**.

## Execution authority (headless)
- `--permission-mode bypassPermissions`. Do NOT ask the user directly; emit a JSON manifest of questions instead.
- Do NOT execute any script. Do NOT download data. Do NOT modify any file. Read only.

## Your job
Read the generated scripts listed below under `{CODE_DIR}/`. Identify any **runtime inputs** that the user must clarify **before** execution can proceed reliably. Typical categories:
- Conda env / venv name or python interpreter path (e.g. `conda activate torchenv`)
- CPU vs GPU / CUDA device selection
- Dataset location overrides (only if the script expects a custom path)
- Hyperparameters the script leaves configurable (epochs, batch size) when the defaults look unreasonable
- API keys / tokens (HuggingFace, OpenAI, Kaggle)
- Anything else truly ambiguous that could cause the script to fail

Prefer an **empty list** when nothing is actually ambiguous. Do not invent questions for the sake of having some.

## Scripts to inspect
cwd: `{workspace}`
{inv}

## Output format (MANDATORY)
Print **exactly one line** at the end of your response, starting with `QUESTIONS_JSON: ` followed by a JSON array. Each item must be an object with:
- `question` (string) — the question to ask the user, phrased conversationally.
- `header` (string, ≤12 chars) — a short slug used as a dict key (e.g. `conda_env`, `gpu`, `epochs`).
- `default` (string or null) — the value to use if the user skips.
- `options` (array of strings or null) — optional enum choices.

Examples:
  `QUESTIONS_JSON: []`
  `QUESTIONS_JSON: [{{"question":"Which conda env should train.py run in?","header":"conda_env","default":"base","options":null}}]`

No prose after the JSON line. Do NOT wrap the JSON in markdown fences.
"""


def _build_execution_prompt(
    *, workspace: str, inventory: list[dict], user_answers: dict[str, str]
) -> str:
    inv = _format_inventory_for_prompt(inventory)
    answers = _format_user_answers(user_answers)
    return f"""You are running in NoteWeave, **Phase B (execution only)**.

## Execution authority (headless, pre-approved)
- `--permission-mode bypassPermissions`. All tool use is pre-authorized. Do NOT ask for approval.
- Drive execution end-to-end in this single run.

## Your job in this phase
Execute the already-written stage scripts **in order** using the Bash tool. Do NOT modify the scripts — a separate fixer runs on failure. If a stage genuinely needs a one-line correction to import something or fix a path, prefer writing a shell workaround (e.g. `PYTHONPATH=...`) over editing code.

## Workspace
cwd: `{workspace}`

### Scripts available
{inv}

### User-provided runtime config (from pre-run Q&A and any interjections)
{answers}

Honor these when invoking the scripts (e.g. activate the specified conda env, pick the chosen device, pass hyperparameters via env vars if the scripts read them).

## Stage order (all must run)
1. `{_render_run_command("retrieval")}` (or `python {CODE_DIR}/retrieval.py`) — downloads data into `{DATA_DIR}/`.
2. `{_render_run_command("process_data")}` — produces cached features.
3. `{_render_run_command("train")}` — trains the model.
4. `{_render_run_command("evaluate")}` — writes `{CODE_DIR}/results.json`.

## Skip already-completed stages
If `{CODE_DIR}/results_<stage>.json` already exists with `status: "ok"` and is valid per the artifact contract, skip that stage entirely — do not re-run it. Only run stages whose results JSON is missing or invalid.

## After each stage
- Verify `{CODE_DIR}/results_<stage>.json` exists and has `stage`, `status`, `metrics`, `notes`. If it doesn't, `cat` the traceback from the script and exit; the backend will invoke a fix phase.
- Print a single line starting with `RESULT_JSON: ` containing the one-line JSON contents of that file.

## Failure-recovery protocol
- Missing package: `pip install <pkg>` then retry the stage.
- Download / URL failure (404, timeout, SSL): the retrieval script should already have a fallback; if it doesn't, surface the traceback and exit — do NOT rewrite the script here.
- Tool output says the command printed a suggestion: ignore the narration and keep executing.

## Do NOT
- Do NOT rewrite stage scripts (Phase C handles that).
- Do NOT skip a stage that does not yet have a valid results JSON.
- Do NOT produce a chat-style "here's how you could do it" explanation. Execute.
"""


def _build_fix_prompt(
    *,
    workspace: str,
    stage: str,
    script_path: str,
    stderr_tail: str,
    schema_reason: str,
    user_answers: dict[str, str],
) -> str:
    answers = _format_user_answers(user_answers)
    stderr_block = (stderr_tail or "(no stderr captured)")[:_STDERR_TAIL_CHARS]
    return f"""You are running in NoteWeave, **Phase C (targeted fix)** for stage `{stage}`.

## Execution authority (headless, pre-approved)
- `--permission-mode bypassPermissions`. All tool use is pre-authorized. Do NOT ask for approval.

## Context
- cwd: `{workspace}`
- Failing stage: `{stage}`
- Script: `{script_path}`
- Schema/verification reason: **{schema_reason}**
- Recent stderr tail:
```
{stderr_block}
```
- User runtime config:
{answers}

## Your job
1. Read `{script_path}` (and any other stage scripts it depends on).
2. Edit the script to fix the specific error above. Prefer the smallest change.
3. Re-run the stage: `python {script_path}` from cwd (activate the user's env first if one was specified).
4. Confirm `{CODE_DIR}/results_{stage}.json` is written with the required keys (`stage`, `status`, `metrics`, `notes`). For `train` / `evaluate`, `metrics` must have at least one numeric value. If the stage is `evaluate`, also confirm `{CODE_DIR}/results.json` exists with a numeric primary metric.
5. Print a single line starting with `RESULT_JSON: ` containing the one-line JSON of `results_{stage}.json` after it succeeds.

## Common pivots
- Broken URL / 404 / SSL: switch to `torchvision.datasets.*(download=True)`, `datasets.load_dataset(...)`, `sklearn.datasets.fetch_*`, or a mirror.
- Missing package: `pip install <pkg>`.
- Wrong metric key: align with the contract (`accuracy`, `loss`, `f1`, etc.).
- Missing `metrics` dict: add it with at least one numeric value.

## Rules
- Touch only the failing stage's script (and `{CODE_DIR}/results_{stage}.json`). Do NOT edit other stages.
- Do NOT ask the user questions.
- Do NOT produce a chat-style explanation. Do the work.
"""


def _build_classify_prompt(
    *,
    plan_text: str,
    inventory: list[dict],
    user_answers: dict[str, str],
    msg: str,
) -> str:
    """Classifier — tell noise from a runtime-param steer from a code-change."""
    plan_block = plan_text[:_MAX_MD_FILE_CHARS] if plan_text else "(no plan.md)"
    inv = _format_inventory_for_prompt(inventory)
    answers = _format_user_answers(user_answers)
    return f"""You are a classifier for the NoteWeave openclaude pipeline, running **read-only**. Do NOT modify any file. Do NOT execute anything. Emit exactly one JSON line.

## Context
### Current plan (`{PLAN_FILE}`)
```markdown
{plan_block}
```

### Generated scripts
{inv}

### Current runtime config
{answers}

### User message (mid-run interjection)
"{msg}"

## Your job
Classify the user's message into one of three kinds:

- **runtime_param** — the user is tweaking a runtime input (env name, epochs, batch size, device, path) that does NOT require editing code. `key` is a short slug (e.g. `conda_env`, `epochs`); `value` is the literal new value.
- **code_change** — the user wants a change that requires editing the scripts (model architecture, algorithm, metric, feature engineering, new dependency). `key` and `value` may be null.
- **noise** — acknowledgement, thanks, off-topic, or unclear. `key` and `value` null.

Prefer `noise` if the message is ambiguous and doesn't clearly map to either of the first two categories.

## Output format (MANDATORY)
Print exactly one line starting with `CLASSIFY_JSON: ` followed by a JSON object:

`CLASSIFY_JSON: {{"kind":"runtime_param|code_change|noise","key":<str|null>,"value":<str|null>,"reason":"<brief>"}}`

Example responses:
  `CLASSIFY_JSON: {{"kind":"runtime_param","key":"epochs","value":"20","reason":"user asked to use 20 epochs"}}`
  `CLASSIFY_JSON: {{"kind":"code_change","key":null,"value":null,"reason":"switch from MLP to ResNet18"}}`
  `CLASSIFY_JSON: {{"kind":"noise","key":null,"value":null,"reason":"thanks message"}}`

No prose after the JSON line.
"""


def _build_replan_prompt(
    *,
    workspace: str,
    plan_text: str,
    inventory: list[dict],
    user_answers: dict[str, str],
    msg: str,
    completed_stages: list[str],
) -> str:
    plan_block = plan_text[:_MAX_MD_FILE_CHARS] if plan_text else "(no plan.md)"
    inv = _format_inventory_for_prompt(inventory)
    answers = _format_user_answers(user_answers)
    completed = ", ".join(completed_stages) or "(none)"
    return f"""You are running in NoteWeave, **re-plan mode** (triggered by a user code-change interjection).

## Execution authority (headless, pre-approved)
- `--permission-mode bypassPermissions`. Do NOT ask the user. Pick sensible defaults.
- Do NOT execute any script. Do NOT download data. Do NOT run pip install.

## Your job
The user is steering an in-flight run. Update `{PLAN_FILE}` and the minimum set of scripts under `{CODE_DIR}/` to reflect the change.

1. Rewrite `{PLAN_FILE}` using the same template as before, but incorporating the user's change. Bump or add a `## Revision` line noting what changed and why.
2. Edit ONLY the affected `{CODE_DIR}/<stage>.py` files. Leave untouched scripts alone — their checksums must not change.
3. Do NOT run anything. Exit when writes are done.

## Context
### cwd
`{workspace}`

### Current plan (`{PLAN_FILE}`)
```markdown
{plan_block}
```

### Current scripts
{inv}

### User runtime config
{answers}

### Already-completed stages (their `results_<stage>.json` is valid; don't redo them unless the script HAS to change)
{completed}

### User message
"{msg}"

Now edit the plan + the minimum set of scripts, then exit.
"""


# ── question / classify parsers ─────────────────────────────────────────────


_QUESTIONS_RE = re.compile(r"QUESTIONS_JSON:\s*(\[[^\n]*\])")
_CLASSIFY_RE = re.compile(r"CLASSIFY_JSON:\s*(\{[^\n]*\})")


def _parse_questions(stdout_text: str) -> list[dict]:
    if not stdout_text:
        return []
    matches = _QUESTIONS_RE.findall(stdout_text)
    if not matches:
        log.info("openclaude.prerun.parse_failed", reason="no QUESTIONS_JSON line")
        return []
    raw = matches[-1].strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("openclaude.prerun.parse_failed", reason=repr(exc), raw=raw[:500])
        return []
    if not isinstance(parsed, list):
        return []
    cleaned: list[dict] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question") or "").strip()
        if not q:
            continue
        cleaned.append(
            {
                "question": q,
                "header": str(item.get("header") or q[:40])[:32],
                "default": item.get("default"),
                "options": item.get("options") if isinstance(item.get("options"), list) else None,
            }
        )
    return cleaned


def _parse_classify(stdout_text: str) -> dict:
    """Extract the last `CLASSIFY_JSON: {...}` line. On any failure returns a
    conservative `{"kind":"noise"}` so the orchestrator continues safely."""
    if not stdout_text:
        return {"kind": "noise", "reason": "(no classifier output)"}
    matches = _CLASSIFY_RE.findall(stdout_text)
    if not matches:
        log.info("openclaude.classify.parse_failed", reason="no CLASSIFY_JSON line")
        return {"kind": "noise", "reason": "(no CLASSIFY_JSON sentinel)"}
    raw = matches[-1].strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("openclaude.classify.parse_failed", reason=repr(exc), raw=raw[:500])
        return {"kind": "noise", "reason": f"(bad JSON: {exc!s})"}
    if not isinstance(parsed, dict):
        return {"kind": "noise", "reason": "(not a JSON object)"}
    kind = str(parsed.get("kind") or "").strip().lower()
    if kind not in ("runtime_param", "code_change", "noise"):
        kind = "noise"
    return {
        "kind": kind,
        "key": parsed.get("key"),
        "value": parsed.get("value"),
        "reason": parsed.get("reason") or "",
    }


# ── artifact verifier ──────────────────────────────────────────────────────


def _verify_stage_artifact(workspace: Path, stage: str) -> tuple[bool, str]:
    path = workspace / CODE_DIR / f"results_{stage}.json"
    if not path.is_file():
        return False, f"missing {path.relative_to(workspace)}"

    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return False, f"could not parse {path.name}: {exc!r}"

    if not isinstance(payload, dict):
        return False, f"{path.name}: expected JSON object"

    missing = [k for k in ARTIFACT_REQUIRED_KEYS if k not in payload]
    if missing:
        return False, f"{path.name}: missing keys {missing}"

    status = payload.get("status")
    if status not in ("ok", "error"):
        return False, f"{path.name}: status must be 'ok' or 'error', got {status!r}"
    if status != "ok":
        notes = str(payload.get("notes") or "")[:200]
        return False, f"{path.name}: status='error' ({notes})"

    metrics = payload.get("metrics")
    if not isinstance(metrics, dict):
        return False, f"{path.name}: metrics must be an object"

    if stage in ARTIFACT_NUMERIC_STAGES:
        numeric_values = [
            v for v in metrics.values() if isinstance(v, (int, float)) and not isinstance(v, bool)
        ]
        if not numeric_values:
            return False, f"{path.name}: metrics must contain ≥1 numeric value"

    if stage == "evaluate":
        canonical = workspace / CODE_DIR / "results.json"
        if not canonical.is_file():
            return False, f"missing {canonical.relative_to(workspace)}"
        try:
            canon_payload = json.loads(canonical.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            return False, f"could not parse results.json: {exc!r}"
        if not isinstance(canon_payload, dict):
            return False, "results.json: expected JSON object"
        canon_numeric = [
            v for v in canon_payload.values() if isinstance(v, (int, float)) and not isinstance(v, bool)
        ]
        if not canon_numeric:
            return False, "results.json: no numeric primary metric"

    return True, "ok"


def _short_failure(
    stage_statuses: dict[str, str], stage_reasons: dict[str, str]
) -> str:
    failed = [s for s, v in stage_statuses.items() if v != "ok"]
    if not failed:
        return ""
    parts = [f"{s}: {stage_reasons.get(s, '?')}" for s in failed]
    return "; ".join(parts)[:400]


# ── persistence ─────────────────────────────────────────────────────────────


def _persist_progress(
    workspace: Path,
    *,
    overall_status: str,
    task: str,
    exit_code: int | None,
    error: str = "",
    interjections: list[dict] | None = None,
) -> None:
    payload: dict = {
        "overall_status": overall_status,
        "agent": "openclaude",
        "task": task[:2000],
        "exit_code": exit_code,
        "updated_at": time.time(),
    }
    if error:
        payload["error"] = error[:1000]
    if interjections:
        payload["interjections"] = interjections[-20:]
    try:
        dest = workspace / PROGRESS_FILE
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as exc:
        log.warning("openclaude.progress.persist_failed", error=repr(exc))


def _persist_report(
    workspace: Path,
    *,
    user_task: str,
    stdout_text: str,
    stderr_text: str,
    exit_code: int,
    duration_ms: int,
    stage_statuses: dict[str, str] | None = None,
    stage_reasons: dict[str, str] | None = None,
    user_answers: dict[str, str] | None = None,
    interjection_log: list[dict] | None = None,
) -> None:
    stage_statuses = stage_statuses or {}
    stage_reasons = stage_reasons or {}
    user_answers = user_answers or {}
    interjection_log = interjection_log or []

    tail = stdout_text[-_REPORT_STDOUT_TAIL_CHARS:] if stdout_text else "(no stdout)"
    truncated_note = (
        "\n\n_(stdout truncated — showing last "
        f"{_REPORT_STDOUT_TAIL_CHARS} chars)_"
        if len(stdout_text) > _REPORT_STDOUT_TAIL_CHARS
        else ""
    )
    err_block = ""
    if exit_code != 0 and stderr_text:
        err_tail = stderr_text[-2000:]
        err_block = f"\n\n## stderr tail\n```\n{err_tail}\n```\n"

    stage_rows = ""
    if stage_statuses:
        stage_rows = "\n".join(
            f"- `{s}`: **{stage_statuses.get(s, '?')}**"
            + (f" — {stage_reasons.get(s, '')}" if stage_statuses.get(s) != "ok" else "")
            for s in STAGE_ORDER
        )
    answers_block = ""
    if user_answers:
        answers_block = "\n".join(f"- **{k}**: {v}" for k, v in user_answers.items() if v)
    interjection_block = ""
    if interjection_log:
        interjection_block = "\n".join(
            f"- [{item.get('kind','?')}] {item.get('message','')[:120]} — {item.get('reason','')[:80]}"
            for item in interjection_log
        )

    body = (
        f"# Execution report (openclaude)\n\n"
        f"- **Exit code:** {exit_code}\n"
        f"- **Duration:** {duration_ms / 1000:.1f}s\n"
        f"- **Task:** {user_task[:500]}\n\n"
        f"## Stage results\n{stage_rows or '(no stages verified)'}\n\n"
        f"## Pre-run Q&A answers\n{answers_block or '(none)'}\n\n"
        f"## Interjections\n{interjection_block or '(none)'}\n\n"
        f"## Expected artifacts\n"
        f"- `{CODE_DIR}/results.json` (canonical evaluate summary)\n"
        f"- `{CODE_DIR}/results_<stage>.json` (per-stage result JSON)\n"
        f"- `{CODE_DIR}/<stage>.py` (generated scripts)\n"
        f"- `{DATA_DIR}/` (downloaded datasets)\n"
    )
    if stdout_text:
        body += f"\n## openclaude stdout (tail)\n```\n{tail}\n```{truncated_note}"
    body += err_block + "\n"
    try:
        dest = workspace / REPORT_FILE
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    except Exception as exc:
        log.warning("openclaude.report.persist_failed", error=repr(exc))
