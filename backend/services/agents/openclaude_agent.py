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
  Phase A    — generate scripts (codegen only, no execution)
  Phase A.5  — inspect (backend renders file tree + fenced script contents)
  Phase A.7  — pre-run Q&A (openclaude emits QUESTIONS_JSON; backend asks user)
  Phase B    — execute scripts (no rewrites; emits RESULT_JSON per stage)
  Phase B.5  — verify per-stage artifacts against ARTIFACT_REQUIRED_KEYS
  Phase C    — fix + rerun on failure, up to MAX_FIX_RETRIES_PER_STAGE per stage

Each phase is a separate `openclaude -p` subprocess in headless bypassPermissions
mode. The backend owns the control flow; openclaude is invoked only for codegen,
question extraction, execution, and targeted fixes.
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

# Buffer-flush size for streaming stdout.
STDOUT_CHUNK_BYTES = 256

# Heartbeat cadence.
HEARTBEAT_INTERVAL_S = 15

# Workspace conventions — kept in sync with services/agents/execution.py.
CODE_DIR = "experiment"
DATA_DIR = "data"
NOTEWEAVE_DIR = ".noteweave"
PROGRESS_FILE = f"{NOTEWEAVE_DIR}/execution_progress.json"
REPORT_FILE = f"{NOTEWEAVE_DIR}/context_execution.md"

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

# Pre-run Q&A defaults.
PRERUN_ANSWER_TIMEOUT_S = 180

# Stderr tail kept per phase for later fix prompts.
_STDERR_TAIL_CHARS = 1500


class OpenClaudeAgent:
    """Multi-phase orchestrator around `openclaude -p` (headless) subprocesses."""

    name = "openclaude"

    def __init__(self, session) -> None:
        self.session = session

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
        env.setdefault("OPENAI_MODEL", env.get("OPENAI_MODEL", "gpt-4o"))

        ws_path = Path(workspace).resolve()
        context_block, ctx_files = _load_noteweave_context(ws_path)
        _ensure_workspace_dirs(ws_path)
        self._argv = argv  # reused across phases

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
            f"- phases: **A** generate → **A.5** inspect → **A.7** pre-run Q&A "
            f"→ **B** execute → **B.5** verify → **C** fix on failure\n\n"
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

        t_run = time.monotonic()

        # ── Phase A — generate scripts ────────────────────────────────────
        await self.session.send_stream(
            self.name, "\n### Phase A — generate scripts\n"
        )
        gen_prompt = _build_generation_prompt(
            workspace=str(ws_path),
            context_block=context_block,
            user_task=user_task,
        )
        exit_a, _stdout_a, stderr_a, dur_a = await self._spawn_openclaude(
            "A-generate", gen_prompt, ws_path, env
        )
        if exit_a != 0:
            tail = (stderr_a or "")[-_STDERR_TAIL_CHARS:] or "(no stderr)"
            await self.session.send_stream(
                self.name,
                f"\nopenclaude (Phase A) exited {exit_a}. stderr tail:\n"
                f"```\n{tail}\n```\n",
            )
            _persist_progress(
                ws_path,
                overall_status="failed",
                task=user_task,
                exit_code=exit_a,
                error=f"Phase A failed: {tail[:400]}",
            )
            return AgentResult(
                output={"exit_code": exit_a, "phase": "A"},
                error=f"openclaude Phase A exited {exit_a}",
            )

        inventory = _script_inventory(ws_path)
        if not inventory:
            err = (
                "openclaude: Phase A produced no scripts under "
                f"`{CODE_DIR}/`. Aborting."
            )
            await self.session.send_stream(self.name, f"\n{err}\n")
            _persist_progress(
                ws_path,
                overall_status="failed",
                task=user_task,
                exit_code=exit_a,
                error=err,
            )
            return AgentResult(output={"exit_code": exit_a, "phase": "A"}, error=err)
        log.info(
            "openclaude.inventory",
            phase="A",
            scripts=[s["path"] for s in inventory],
            total=len(inventory),
        )

        # ── Phase A.5 — inspect ───────────────────────────────────────────
        await self.session.send_stream(
            self.name,
            "\n### Phase A.5 — inspect\n" + _render_inspect_banner(ws_path, inventory),
        )

        # ── Phase A.7 — pre-run Q&A ───────────────────────────────────────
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
        user_answers = await self._collect_answers(questions)
        log.info(
            "openclaude.prerun.answers",
            phase="A7",
            keys=list(user_answers.keys()),
        )
        if not questions:
            await self.session.send_stream(
                self.name,
                "_no runtime questions flagged — proceeding to execute._\n",
            )

        # ── Phase B — execute scripts ─────────────────────────────────────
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
        stderr_b_tail = (stderr_b or "")[-_STDERR_TAIL_CHARS:]

        # ── Phase B.5 — verify + Phase C — fix on failure ─────────────────
        stage_statuses: dict[str, str] = {}
        stage_reasons: dict[str, str] = {}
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
                    stderr_tail=stderr_b_tail,
                    schema_reason=last_reason,
                    user_answers=user_answers,
                )
                _exit_c, _stdout_c, stderr_c, _dur_c = await self._spawn_openclaude(
                    f"C-fix-{stage}-{attempt}", fix_prompt, ws_path, env
                )
                stderr_b_tail = (stderr_c or stderr_b_tail)[-_STDERR_TAIL_CHARS:]
                ok, last_reason = _verify_stage_artifact(ws_path, stage)
                log.info(
                    "openclaude.verify",
                    stage=stage,
                    ok=ok,
                    reason=last_reason,
                    attempt=attempt,
                )
                if ok:
                    fixed = True
                    break

            stage_statuses[stage] = "ok" if fixed else "error"
            stage_reasons[stage] = last_reason

        # ── wrap-up ───────────────────────────────────────────────────────
        overall_ok = all(v == "ok" for v in stage_statuses.values())
        overall_status = "done" if overall_ok else "failed"
        duration_ms = int((time.monotonic() - t_run) * 1000)
        log.info(
            "openclaude.summary",
            stages=stage_statuses,
            duration_ms=duration_ms,
            overall=overall_status,
        )
        _persist_progress(
            ws_path,
            overall_status=overall_status,
            task=user_task,
            exit_code=0 if overall_ok else (exit_b or 1),
            error="" if overall_ok else _short_failure(stage_statuses, stage_reasons),
        )
        _persist_report(
            ws_path,
            user_task=user_task,
            stdout_text="",
            stderr_text=stderr_b_tail,
            exit_code=0 if overall_ok else (exit_b or 1),
            duration_ms=duration_ms,
            stage_statuses=stage_statuses,
            stage_reasons=stage_reasons,
            user_answers=user_answers,
        )

        summary_lines = "\n".join(
            f"  • `{s}`: **{stage_statuses[s]}**"
            + (f" — {stage_reasons[s]}" if stage_statuses[s] != "ok" else "")
            for s in STAGE_ORDER
        )
        final_inventory = _workspace_inventory(ws_path)
        await self.session.send_stream(
            self.name,
            f"\n### Summary — {overall_status} in {duration_ms / 1000:.1f}s\n"
            f"{summary_lines}\n\n"
            f"**Workspace inventory:**\n{final_inventory}\n",
        )

        return AgentResult(
            output={
                "exit_code": 0 if overall_ok else (exit_b or 1),
                "stages": stage_statuses,
                "user_answers": user_answers,
            },
            error="" if overall_ok else _short_failure(stage_statuses, stage_reasons),
        )

    # ── helpers ───────────────────────────────────────────────────────────

    def _build_argv(self) -> list[str] | None:
        """Prefer a globally installed `openclaude`; fall back to `npx -y ...`."""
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
        """Run a single `openclaude -p` subprocess with stdout streaming,
        heartbeats, and stderr capture.

        Returns `(exit_code, stdout_text, stderr_text, duration_ms)`. Callers
        own interpretation; this helper never raises on non-zero exit — it just
        reports it.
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
            return None, "", f"spawn failed: {exc!r}", 0

        stdout_task = asyncio.create_task(self._pump_stdout(proc.stdout, phase_label))
        stderr_task = asyncio.create_task(self._drain(proc.stderr))
        heartbeat_task = asyncio.create_task(
            self._heartbeat(proc, ws_path, t0, phase_label)
        )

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

        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        stdout_chunks = await stdout_task
        stderr_text = await stderr_task
        stdout_text = "".join(stdout_chunks)
        duration_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "openclaude.phase.end",
            phase=phase_label,
            exit_code=exit_code,
            duration_ms=duration_ms,
            stdout_chars=len(stdout_text),
            stderr_chars=len(stderr_text),
        )
        return exit_code, stdout_text, stderr_text, duration_ms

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
        """Drive the Phase A.7 ask_user loop. Each question is pushed to the
        sidebar; we await the reply with a bounded timeout and fall back to the
        question's `default` when the user stays silent."""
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
    """Drop the raw-stdout sections from prior context_execution.md before
    re-injecting it — previous runs' chatter biases the next one."""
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
    """Walk `experiment/` for scripts, return `[{path, size, sha}]`."""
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
    """Render the file-tree + fenced script bodies the sidebar shows before
    execution."""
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
    """Best-effort mapping stage → script path from inventory; fall back to
    the canonical `experiment/<stage>.py` even if openclaude forgot to write it
    (the fix phase will create it)."""
    for item in inventory:
        rel = item["path"]
        base = Path(rel).stem
        if base == stage:
            return rel
    return f"{CODE_DIR}/{stage}.py"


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


def _build_generation_prompt(
    *, workspace: str, context_block: str, user_task: str
) -> str:
    """Phase A — codegen only. NO execution, NO downloads."""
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
    """Phase A.7 — read the generated scripts and emit QUESTIONS_JSON."""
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
    """Phase B — execute the already-written scripts. No rewrites."""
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

### User-provided runtime config (from pre-run Q&A)
{answers}

Honor these when invoking the scripts (e.g. activate the specified conda env, pick the chosen device, pass hyperparameters via env vars if the scripts read them).

## Stage order (all must run)
1. `{_render_run_command("retrieval")}` (or `python {CODE_DIR}/retrieval.py`) — downloads data into `{DATA_DIR}/`.
2. `{_render_run_command("process_data")}` — produces cached features.
3. `{_render_run_command("train")}` — trains the model.
4. `{_render_run_command("evaluate")}` — writes `{CODE_DIR}/results.json`.

## After each stage
- Verify `{CODE_DIR}/results_<stage>.json` exists and has `stage`, `status`, `metrics`, `notes`. If it doesn't, `cat` the traceback from the script and exit; the backend will invoke a fix phase.
- Print a single line starting with `RESULT_JSON: ` containing the one-line JSON contents of that file.

## Failure-recovery protocol
- Missing package: `pip install <pkg>` then retry the stage.
- Download / URL failure (404, timeout, SSL): the retrieval script should already have a fallback; if it doesn't, surface the traceback and exit — do NOT rewrite the script here.
- Tool output says the command printed a suggestion: ignore the narration and keep executing.

## Do NOT
- Do NOT rewrite stage scripts (Phase C handles that).
- Do NOT skip a stage.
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
    """Phase C — targeted fix for one failing stage."""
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


# ── question parser ─────────────────────────────────────────────────────────


_QUESTIONS_RE = re.compile(r"QUESTIONS_JSON:\s*(\[[^\n]*\])")


def _parse_questions(stdout_text: str) -> list[dict]:
    """Extract the last `QUESTIONS_JSON: [...]` line from openclaude's output.
    Robust to surrounding noise; returns [] on any parse failure."""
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


# ── artifact verifier ──────────────────────────────────────────────────────


def _verify_stage_artifact(workspace: Path, stage: str) -> tuple[bool, str]:
    """Check `experiment/results_<stage>.json` against the artifact contract.
    Mirrors `execution.py:_verify_stage_artifacts` but inlined (no LangGraph
    state coupling)."""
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
    """One-line summary of which stages failed and why — for AgentResult.error
    and progress persistence."""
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
) -> None:
    payload = {
        "overall_status": overall_status,
        "agent": "openclaude",
        "task": task[:2000],
        "exit_code": exit_code,
        "updated_at": time.time(),
    }
    if error:
        payload["error"] = error[:1000]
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
) -> None:
    stage_statuses = stage_statuses or {}
    stage_reasons = stage_reasons or {}
    user_answers = user_answers or {}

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

    body = (
        f"# Execution report (openclaude)\n\n"
        f"- **Exit code:** {exit_code}\n"
        f"- **Duration:** {duration_ms / 1000:.1f}s\n"
        f"- **Task:** {user_task[:500]}\n\n"
        f"## Stage results\n{stage_rows or '(no stages verified)'}\n\n"
        f"## Pre-run Q&A answers\n{answers_block or '(none)'}\n\n"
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
