"""
agents/base.py — ReACT agent base class using native tool calling.

Supports both OpenAI and Anthropic providers via the `llm_provider` class attribute.
Tools are called via the API's function calling mechanism — no text parsing needed.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from core.logger import get_logger
from services.agents.types import Tool, AgentResult  # noqa: F401 — re-exported
from services.agents.prompts.base import build_system_prompt
from services.agents.prompts.utils import current_user_instruction_block
from services.tools.common import plan_tool, plan_update_tool
from services.tools.filesystem import file_tools, write_file_tool, bash_tool, finish_tool
from services.tools.memory import read_memory_tool, write_memory_tool
from services.tools.web import read_url_tool
from utils.llm_utils import GENERAL_MODEL, CODING_MODEL


# ── Per-turn LLM I/O capture (debug audit trail) ─────────────────────────────
# Writes one JSONL record per LLM call to backend/logs/llm_io.jsonl with
# the full system prompt, message tail, response text, and tool calls.
# Use this to audit "what did the model actually see" when a turn produces
# a surprising or hallucinated reply. Disable with NW_LOG_LLM_IO=0.
#
# Cheap (~50-200KB per turn) and rotated externally by you (mv / truncate)
# when it grows too large. No structured-log noise — this is a separate
# file so the main logs stay scannable.

_LLM_IO_PATH = Path(__file__).parent.parent.parent / "logs" / "llm_io.jsonl"
_LLM_IO_ENABLED = os.environ.get("NW_LOG_LLM_IO", "1") != "0"


def _dump_llm_io(
    *,
    agent: str,
    provider: str,
    model: str,
    iteration: int,
    session_id: str,
    system_prompt: str,
    messages_tail: list[dict],
    response_text: str = "",
    tool_uses: list[dict] | None = None,
    phase: str = "request",
    error: str = "",
) -> None:
    """Append one JSON line capturing input + output of a single LLM call.
    `phase` is 'request' (pre-call) or 'response' (post-call) so a pair
    of lines bookend each iteration."""
    if not _LLM_IO_ENABLED:
        return
    try:
        _LLM_IO_PATH.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "phase": phase,
            "agent": agent,
            "provider": provider,
            "model": model,
            "iteration": iteration,
            "session_id": session_id,
        }
        if phase == "request":
            record["system_prompt"] = system_prompt
            record["system_chars"] = len(system_prompt or "")
            record["messages"] = messages_tail
            record["messages_count"] = len(messages_tail)
        else:  # response
            record["response_text"] = response_text
            record["response_chars"] = len(response_text or "")
            record["tool_uses"] = tool_uses or []
            if error:
                record["error"] = error
        with _LLM_IO_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        # Never let debug logging break a turn.
        pass


# Tools that should never trigger a permission prompt in ask mode. These are
# internal agent bookkeeping, user-interaction primitives, or zero-risk state
# updates — prompting for them would just generate noise.
#
# Anything NOT in this set is considered a real-work tool (external API calls,
# file writes, shell, downloads, analysis, search) and will be gated.
_UNGATED_TOOLS = {
    # User-interaction / control flow
    "ask_user", "ask_user_batch", "chat", "finish",
    # Plan scaffolding (the plan itself is a user-visible block, not an action)
    "plan", "plan_update",
    # Orchestrator-internal routing — handing a task off to another agent is
    # not a side-effecting action from the user's perspective.
    "route_to_agent", "run_continuation",
    # Brief finalization just persists a structured dict — no IO.
    "finalize_brief",
    # Per-session memory — read/append to .noteweave/memory.md is bookkeeping
    # for context continuity, not a user-visible side effect.
    "read_memory", "write_memory",
}

logger = logging.getLogger(__name__)
log = get_logger(__name__)


class ReACTAgent:
    """
    Base ReACT agent using native tool calling.
    Set `llm_provider = "anthropic"` in subclass to use Claude instead of OpenAI.
    """

    name: str = "agent"
    static_prompt: str = ""
    # Safety cap. The PRIMARY stop signal is the per-user token budget
    # (see `_check_user_token_budget`). This cap only fires if a user has
    # effectively-unlimited tokens AND the agent is in a runaway loop.
    # Sized so legitimate long runs (deep exploration, long coding sessions)
    # finish well below it; tune per-agent only if there's a specific reason.
    max_iterations: int = 200
    llm_provider: str = "openai"  # "openai" or "anthropic"
    # Reasoning effort for gpt-5 family. None = let the model default (full
    # reasoning). "minimal" / "low" / "medium" / "high" map to the OpenAI
    # API knob. Set to "minimal" for routing/fast agents so they don't sit
    # in reasoning mode when the user picks gpt-5/5.4/5.5 for everything.
    # Ignored on Anthropic models (no equivalent knob).
    reasoning_effort: str | None = None

    enable_bash: bool = False
    enable_read_file: bool = True
    enable_write_file: bool = False
    # When True, the agent's LLM text deltas are NOT streamed to the chat
    # (its preamble like "Searching papers..." stays internal). Sub-agents
    # spawned by LeadAgent set this — only the Lead's text reaches the user.
    suppress_text_stream: bool = False
    # plan + plan_update belong to agents that own requirements-gathering
    # (orchestrator, scoping). Exploration/coding/draft don't plan; they
    # execute a brief handed to them. Opt in per subclass.
    enable_plan: bool = False

    # Tools that end the agent's run. After processing all tool calls in
    # an iteration, if ANY of them named here was in the batch, the loop
    # exits with the result of the last terminal tool. `finish` always
    # short-circuits (returns immediately mid-batch); other tools in this
    # set let their iteration finish (so a chat+route batch runs both)
    # and then exit. Override per-subclass.
    #
    # Why this exists: the orchestrator's `chat` tool is meant for
    # greetings / one-shot replies — it's the LAST thing it does. Without
    # this set, the orchestrator LLM would call `chat` then re-enter the
    # loop, generate another greeting variation, call `chat` again, and
    # repeat 3x before eventually calling `finish` (real bug from
    # 2026-05-01: user said "Hi how are you?" and got three near-identical
    # intro messages stacked in the chat). Marking `chat` terminal on
    # OrchestratorAgent caps that at one greeting.
    terminal_tools: set[str] = frozenset({"finish"})

    def __init__(self, session) -> None:
        self.session = session
        self._tools: dict[str, Tool] = {}

        # Stream-scrubber state. Lazily reset at the start of each LLM call,
        # but initialized here so callbacks never see uninitialized attrs.
        self._scrub_buffer: str = ""
        self._scrub_in_drop_block: bool = False

        # Multi-turn context (set in run() if pipeline passed it; defaults
        # here so sub-agents called without context still work).
        self._history_turns: list[dict] = []
        self._history_summary: str = ""
        self._user_instruction: str = ""
        # Pinned by compact_history on first non-trivial user message and
        # forwarded through every turn afterwards so the model can always
        # re-anchor on the user's actual goal even after deep compaction.
        self._original_problem: str = ""

        # Per-agent model override. The frontend settings panel writes
        # `model_overrides: {scoping: "gpt-5.4", exploration: "gpt-5.5", ...}`
        # to session state on connect. Apply the matching entry now so the
        # rest of __init__ + the LLM call sites see a consistent model.
        # Provider is derived from the model id prefix — picking a Claude
        # model on an OpenAI-default agent automatically routes through the
        # Anthropic path.
        overrides = (session.state.get("model_overrides") or {}) if session else {}
        override_model = (overrides.get(self.name) or "").strip()
        if override_model:
            self.model_id = override_model
            self.llm_provider = (
                "anthropic" if override_model.lower().startswith("claude") else "openai"
            )
        else:
            # Default to the constants for this provider. The OpenAI/Anthropic
            # call sites still reference GENERAL_MODEL / CODING_MODEL when
            # `self.model_id` is empty, preserving prior behavior.
            self.model_id = ""

        if self.enable_read_file:
            for t in file_tools():
                self.register_tool(t)
        if self.enable_write_file:
            self.register_tool(write_file_tool())
        if self.enable_bash:
            self.register_tool(bash_tool())
        # read_url is universal — every agent can fetch a URL's text, chunked
        # via offset/limit. Uses Tavily /extract primary, raw HTML fallback.
        self.register_tool(read_url_tool())
        # Persistent per-session memory — every agent can read/write
        # .noteweave/memory.md to carry durable context across turns.
        self.register_tool(read_memory_tool(self.name))
        self.register_tool(write_memory_tool(self.name))
        self.register_tool(finish_tool())
        if self.enable_plan:
            self.register_tool(plan_tool(self.name))
            self.register_tool(plan_update_tool(self.name))

    def register_tool(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    # ── Stream scrubber ──────────────────────────────────────────────────────
    #
    # gpt-5-mini (and other reasoning models) emit ReAct-style narration text
    # BEFORE tool calls — e.g.:
    #   "Thought: scope_brief is already set, so I'll route to exploration\n"
    # That text would normally stream straight to the user via send_stream and
    # leak internal jargon (scope_brief, found_papers, pipeline state, etc.).
    # We buffer deltas until newlines, then drop any line that matches a
    # "this is the model thinking aloud" pattern. Partial trailing text is
    # held in the buffer until the next newline arrives — never streamed.
    #
    # State is per-agent-turn: reset by `_reset_stream_scrubber()` before
    # each model call so a fresh turn starts with an empty buffer.

    # Patterns that indicate a line is internal reasoning, not user content.
    # Match case-insensitively at the start of a line (after whitespace).
    _SCRUBBER_LINE_PREFIXES = (
        "thought:",
        "reasoning:",
        "thinking:",
        "internal:",
        "scratchpad:",
        "deliberation:",
        "plan:",
        "step ",
        "step:",
    )

    # Substrings that, if present anywhere in a line, mark the line as leak
    # of internal state-block jargon. Conservative — only words that have no
    # legitimate place in a user-facing reply.
    _SCRUBBER_LINE_SUBSTRINGS = (
        "scope_brief",
        "found_papers",
        "paper_records",
        "paper_texts",
        "instructions_md",
        "pipeline state",
        "current pipeline state",
        "state suggests",
        "state_keys",
        "orchestrator_task_history",
        "_last_user_message",
        "_last_handoff_brief",
        "model_overrides",
        "original_problem",
        "history_summary",
        "preferred_providers",
        "preferred_venue",
        "dataset_search_results",
        "query_session_id",
        "is set\n",
        "is SET\n",
        ": SET",
        ": empty",
    )

    def _reset_stream_scrubber(self) -> None:
        """Clear the scrubber's per-turn buffer state."""
        self._scrub_buffer: str = ""
        self._scrub_in_drop_block: bool = False
        # Per-turn linkify dedup: arxiv/doi anchors we've already injected
        # into the streamed text. Without this, a generic short title like
        # "World Models" would re-link on every line where the LLM mentions
        # it (and worse, hijack longer-title lines whose full title only
        # CONTAINS "World Models"). One link per paper per turn.
        self._scrub_linked_anchors: set[str] = set()

    def _linkify_line(self, line: str) -> str:
        """Inject `(arxiv:<id>)` tokens after first paper-title mentions
        on a single completed line so the FE renders clickable pills.

        Runs per-line in the stream path (titles almost always fit on
        one line, so per-line matching is sound). Each anchor is injected
        AT MOST ONCE per turn — short generic titles like "World Models"
        would otherwise hijack longer titles that contain them as a
        substring on later lines.
        """
        if not line.strip():
            return line
        try:
            sources: list[dict] = []
            if hasattr(self, "session") and hasattr(self.session, "state"):
                for key in ("found_papers", "paper_records", "papers"):
                    v = self.session.state.get(key)
                    if isinstance(v, list):
                        sources.extend(v)
            if not sources:
                return line
            from utils.paper_linkify import linkify_paper_mentions, _paper_anchor
            already = getattr(self, "_scrub_linked_anchors", set())
            # Strip papers we've already linked this turn so a short
            # title like "World Models" can't keep firing.
            remaining = [
                p for p in sources
                if _paper_anchor(p) and _paper_anchor(p) not in already
            ]
            if not remaining:
                return line
            new_line = linkify_paper_mentions(line, remaining)
            # Detect which anchors got injected this call so we can
            # exclude them on future lines.
            if new_line != line:
                for p in remaining:
                    a = _paper_anchor(p)
                    if a and a.replace("(", "").replace(")", "") in new_line and a.replace("(", "").replace(")", "") not in line:
                        already.add(a)
                self._scrub_linked_anchors = already
            return new_line
        except Exception:
            return line

    def _scrub_stream_delta(self, delta: str) -> str:
        """Buffer text deltas; emit only lines that aren't internal-reasoning
        leaks. Returns the cleaned text to actually stream to the user.

        Strategy:
          - Accumulate delta into self._scrub_buffer.
          - Pop complete lines (text up to and including '\n'); for each,
            decide whether to keep or drop, then concatenate kept lines.
          - Leave any partial trailing text in the buffer — never stream it
            mid-line, because we can't decide until we see the newline.
          - 'Thought:' line drops itself plus any INDENTED continuation
            lines. A line that starts at column 0 with normal text
            terminates the drop block — that's a new paragraph and we
            want to keep it.
        """
        if not delta:
            return ""
        self._scrub_buffer += delta
        out_parts: list[str] = []
        while "\n" in self._scrub_buffer:
            line, self._scrub_buffer = self._scrub_buffer.split("\n", 1)
            line_with_nl = line + "\n"
            stripped = line.lstrip()
            stripped_lower = stripped.lower()
            is_indented = bool(line) and line[0] in (" ", "\t")
            is_blank = not stripped

            # In-drop-block: keep dropping ONLY indented continuations or
            # blank lines. The first non-indented, non-blank line ends the
            # block and is processed as a fresh line below.
            if self._scrub_in_drop_block:
                if is_indented or is_blank:
                    continue
                self._scrub_in_drop_block = False
                # fall through — line gets evaluated below

            # Line-prefix match (case-insensitive). Starts a drop block.
            if any(stripped_lower.startswith(p) for p in self._SCRUBBER_LINE_PREFIXES):
                self._scrub_in_drop_block = True
                continue

            # Substring match for known internal-state jargon.
            if any(s.lower() in stripped_lower for s in self._SCRUBBER_LINE_SUBSTRINGS):
                continue

            out_parts.append(self._linkify_line(line) + "\n")
        return "".join(out_parts)

    def _flush_stream_scrubber(self) -> str:
        """Emit any buffered text that didn't end with a newline. Called
        once per turn after the model finishes streaming, so trailing
        content that's NOT a Thought-style preamble still reaches the user.
        Returns the cleaned residual."""
        if not self._scrub_buffer:
            return ""
        line = self._scrub_buffer
        self._scrub_buffer = ""
        stripped = line.lstrip().lower()
        if any(stripped.startswith(p) for p in self._SCRUBBER_LINE_PREFIXES):
            return ""
        if any(s.lower() in stripped for s in self._SCRUBBER_LINE_SUBSTRINGS):
            return ""
        if self._scrub_in_drop_block:
            self._scrub_in_drop_block = False
            return ""
        return self._linkify_line(line)

    # ── Tool schemas ─────────────────────────────────────────────────────────

    def _openai_tools(self) -> list[dict]:
        return [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in self._tools.values()
        ]

    def _anthropic_tools(self) -> list[dict]:
        return [
            {"name": t.name, "description": t.description, "input_schema": t.parameters}
            for t in self._tools.values()
        ]

    # ── Prompt building ──────────────────────────────────────────────────────

    def _build_system_prompt(self) -> str:
        workspace_summary = self.session.workspace_summary or f"Workspace: {self.session.workspace_path or 'unknown'}"
        static_prefix = self.static_prompt

        # Append current-mode + plan context so the LLM knows the runtime rules.
        mode = "auto"
        plan_text = ""
        try:
            mode = self.session.get_mode()
            plan_json = self.session.store.get_plan()
            if plan_json:
                try:
                    plan_obj = json.loads(plan_json)
                    lines = []
                    if plan_obj.get("rationale"):
                        lines.append(f"Rationale: {plan_obj['rationale']}")
                    if plan_obj.get("checklist"):
                        lines.append("Checklist:\n- " + "\n- ".join(plan_obj["checklist"]))
                    if plan_obj.get("steps"):
                        lines.append("Steps:\n" + "\n".join(f"{i+1}. {s}" for i, s in enumerate(plan_obj["steps"])))
                    if plan_obj.get("tools"):
                        lines.append("Planned tools: " + ", ".join(plan_obj["tools"]))
                    plan_text = "\n".join(lines)
                except Exception:
                    plan_text = plan_json
        except Exception:
            pass

        runtime_block_parts = [f"\n\n## Runtime\n- Current mode: **{mode}**"]
        if mode == "auto":
            # Auto = META mode. The agent picks the right interaction level per
            # action (like Claude Code's Auto): just-do routine work, ask before
            # costly/irreversible ones, plan before large unseen multi-step work.
            if self.name == "scoping":
                runtime_block_parts.append(
                    "- In auto mode, scoping still runs its structured "
                    "`ask_user_batch` questionnaire — that IS scoping's "
                    "deliverable. Other agents adapt their interaction level."
                )
            else:
                runtime_block_parts.append(
                    "- **Auto mode — choose the best handling per action.** "
                    "Judge each step and pick:\n"
                    "    • Routine, reversible, low-stakes work (search, read, analyze, "
                    "write a file the user requested) → just DO it, no asking.\n"
                    "    • A genuinely ambiguous choice where a wrong guess wastes real "
                    "work, OR a destructive/irreversible/external-facing action → ask "
                    "the user a focused `ask_user` question first.\n"
                    "    • A large multi-step task the user hasn't seen a breakdown of "
                    "→ lay out a short plan and confirm before the expensive parts.\n"
                    "  Bias toward action for clear requests; check in only when a "
                    "mistake would be costly or irreversible. Never ask about pure "
                    "stylistic defaults — pick one and note it."
                )
        elif mode == "execute":
            # Execute = "Run automatically" — the old auto behavior. Run to
            # completion without check-ins. Scoping still asks its questionnaire.
            if self.name == "scoping":
                runtime_block_parts.append(
                    "- In run-automatically mode, scoping still runs its "
                    "`ask_user_batch` questionnaire — that IS its deliverable."
                )
            else:
                runtime_block_parts.append(
                    "- **Run-automatically mode — do not nudge or ask.** Run to "
                    "completion without check-ins. Do NOT call `ask_user` to clarify "
                    "scope, depth, or format. Pick sensible defaults and EXECUTE. Only "
                    "ask on a HARD blocker (missing credentials, destructive irreversible "
                    "action, or factual ambiguity no default resolves)."
                )
        elif mode == "ask":
            runtime_block_parts.append(
                "- In ask mode, every non-trivial tool call is gated by a user permission prompt. "
                "Batch fewer tool calls per turn and prefer ask_user to clarify before acting."
            )
        elif mode == "plan":
            # Only instruct the agent to call `plan(...)` if the plan tool is
            # actually registered. Otherwise the LLM emits a function_call to
            # a non-existent tool and OpenAI rejects with HTTP 400
            # ("no function named 'plan' was specified in the 'functions'
            # parameter"). Agents like ExplorationAgent that don't enable
            # plan get the softer "be deliberate" guidance instead.
            if self.enable_plan:
                runtime_block_parts.append(
                    "- In plan mode, call `plan(...)` ONCE at the start to record a checklist, "
                    "steps, rationale, and intended tools. After the plan exists, EXECUTE it — "
                    "do NOT call `plan(...)` again (that creates a re-plan loop). To revise an "
                    "existing plan, use `plan_update(...)` to edit it in place. As you complete "
                    "each checklist item, call `plan_update(...)` to mark progress."
                )
            else:
                runtime_block_parts.append(
                    "- In plan mode, operate deliberately: before each tool call, briefly state in your "
                    "Thought what you intend to do and why. This agent does not have a structured plan "
                    "tool, so just narrate your steps clearly."
                )
        # Regardless of mode, if a plan with a checklist exists, instruct the
        # agent to keep plan_update in sync so the UI can render live progress.
        # Skip if plan tools aren't registered — same crash mode as above.
        if plan_text and "Checklist:" in plan_text and self.enable_plan:
            runtime_block_parts.append(
                "- Keep the checklist live: before starting an item, call `plan_update(index, status='in_progress')`; "
                "when finished, call `plan_update(index, status='done')`. The UI renders this as a live TODO list."
            )
        if plan_text:
            runtime_block_parts.append(f"\n### Current plan\n{plan_text}")

        # Recency anchor: surface the user's most recent literal instruction
        # so the model doesn't drift toward older history.
        instr_block = current_user_instruction_block(self._user_instruction)
        if instr_block:
            runtime_block_parts.append(instr_block)
        static_prefix = (static_prefix or "") + "".join(runtime_block_parts)

        return build_system_prompt(
            static_prefix=static_prefix,
            tools_block="",
            workspace_summary=workspace_summary,
        )

    # ── Permission / plan helpers ────────────────────────────────────────────

    def _summarize_tool_call(self, tool_name: str, tool_args: dict) -> str:
        """Plain-English summary of what the agent wants to do. Shown in the
        Ask-mode permission prompt. Not exposed to the LLM."""
        summaries = {
            "search_papers": "search for academic papers",
            "search_datasets": "search for datasets",
            "download_and_read": "download and read papers",
            "deep_analysis": "run a deep analysis on papers",
            "write_instructions": "write an experimental plan file",
            "finalize_brief": "finalize the research brief",
            "read_file": "read a file from the workspace",
            "write_file": "write a file to the workspace",
            "bash": "run a shell command",
            "run_code": "run code",
            "list_files": "list files in the workspace",
            "grep_file": "search inside a file",
        }
        verb = summaries.get(tool_name, f"call `{tool_name}`")
        # Summary is short prose only; the extension shows query/path/command in the
        # permission body separately so it is never duplicated on a second line.
        return f"Agent wants to {verb}."

    async def _check_plan_consistency(self, tool_name: str) -> str | None:
        """Loose plan-consistency nudge. Returns a short observation string to
        append after the tool runs (not a reject) if the tool wasn't in the
        plan's declared tools. Returns None if on-plan or no plan exists."""
        if tool_name in _UNGATED_TOOLS:
            return None
        try:
            plan_json = self.session.store.get_plan()
        except Exception:
            return None
        if not plan_json:
            return None
        try:
            plan = json.loads(plan_json)
        except Exception:
            return None
        expected = plan.get("tools") or []
        if expected and tool_name not in expected:
            # Use plan_update (not plan) to revise — calling plan() again after
            # a plan exists creates a re-plan loop. plan_update edits in place.
            return (
                f"\n\n[plan-nudge] `{tool_name}` was not in your declared plan tools "
                f"({', '.join(expected)[:200]}). If intentional, just continue executing; "
                f"if the plan needs revising use `plan_update(...)` — do NOT call `plan(...)` "
                f"again (the plan already exists; re-planning loops)."
            )
        return None

    async def _request_permission(self, tool_name: str, tool_args: dict) -> tuple[bool, str]:
        """Ask the user to approve this tool call. Returns (approved, reason)."""
        summary = self._summarize_tool_call(tool_name, tool_args)
        try:
            await self.session.send_permission_request(self.name, tool_name, tool_args, summary)
            decision = await self.session.wait_permission_decision()
        except Exception as e:
            log.warning("permission.error", agent=self.name, tool=tool_name, err=str(e))
            return True, ""  # fail-open to avoid deadlocking the pipeline on a UI bug
        approved = bool(decision.get("approved", False))
        reason = str(decision.get("reason", "") or "")
        return approved, reason

    # ── Tool execution (shared between providers) ────────────────────────────

    async def _execute_tool(self, tool_name: str, tool_args: dict) -> str:
        """Execute a tool and return the observation string."""
        # Check cancellation before each tool execution
        if self.session.store.is_cancelled():
            return "Error: Pipeline cancelled by user."

        if tool_name not in self._tools:
            return f"Error: Unknown tool '{tool_name}'. Available: {list(self._tools.keys())}"

        tool = self._tools[tool_name]
        args_preview = json.dumps(tool_args, default=str)[:200]
        log.info("tool.call", agent=self.name, tool=tool_name, args_preview=args_preview)

        # Auto-mode guardrail: pairs with the auto-mode rule in the system
        # prompt. The user picked auto explicitly to skip clarifying
        # interruptions; if the LLM still emits an `ask_user`, intercept it
        # here and feed back an observation telling it to proceed with
        # sensible defaults. Scoping is exempt — its batch questionnaire IS
        # its deliverable. `ask_user_batch` is also exempt; only the
        # single-shot `ask_user` (free-text nudges from exploration/draft/etc.)
        # is suppressed.
        if tool_name == "ask_user" and self.name != "scoping":
            try:
                mode = self.session.get_mode()
            except Exception:
                mode = "auto"
            if mode == "auto":
                question_preview = str(tool_args.get("question", ""))[:160]
                log.info(
                    "tool.auto_mode_suppressed",
                    agent=self.name,
                    tool=tool_name,
                    question_preview=question_preview,
                )
                return (
                    "Skipped: ask_user is suppressed in auto mode. The user picked "
                    "auto so they don't want clarifying prompts. Pick the most "
                    "reasonable default from the scope brief + recent turns and "
                    "proceed with the next concrete tool call. If you truly cannot "
                    "infer a default (e.g. missing credentials, ambiguous identifier "
                    "that has no safe guess), call `finish` with a brief message "
                    "explaining the blocker rather than asking again."
                )

        # ── Permission gate (ask mode only) ──
        # Ungated: ask_user / finish / plan / chat are always allowed.
        # Remembered-for-session tools bypass prompting.
        if tool_name not in _UNGATED_TOOLS:
            try:
                mode = self.session.get_mode()
            except Exception:
                mode = "auto"
            if mode == "ask" and not self.session.is_tool_remembered(tool_name):
                approved, reject_reason = await self._request_permission(tool_name, tool_args)
                if not approved:
                    msg = "User rejected this tool call."
                    if reject_reason:
                        msg += f" Reason: {reject_reason}"
                    msg += " Re-plan and try a different approach, or ask the user what they want."
                    log.info("tool.rejected", agent=self.name, tool=tool_name)
                    return msg

        started = time.monotonic()
        status = "ok"
        error_str: str | None = None
        try:
            if tool.runs_on_client:
                observation = await self._client_tool_call(tool, tool_args)
            else:
                await self.session.send_action(self.name, tool_name, tool_args)
                observation = await tool.execute(self.session, **tool_args)
        except Exception as e:
            status = "error"
            error_str = f"{type(e).__name__}: {e}"
            log.exception("tool.exception", agent=self.name, tool=tool_name)
            observation = f"Error: {error_str}"

        duration_ms = int((time.monotonic() - started) * 1000)
        obs_preview = (observation[:200] if observation else "(empty)")
        log.info(
            "tool.result",
            agent=self.name,
            tool=tool_name,
            status=status,
            duration_ms=duration_ms,
            obs_chars=len(observation or ""),
            obs_preview=obs_preview,
        )

        # Persist to tool_calls table (fire-and-forget, never raises)
        try:
            from utils.llm_utils import log_tool_call
            await log_tool_call(
                user_id=self.session.user.get("user_id", ""),
                session_id=self.session.session_id,
                agent=self.name,
                tool_name=tool_name,
                duration_ms=duration_ms,
                status=status,
                error=error_str,
            )
        except Exception:
            pass

        # Per-tool observation cap. The previous flat 8000-char limit kept
        # ~2K tokens of EVERY tool result in the agent's message history;
        # for tools like download_and_read (paper bodies) and deep_analysis
        # (full reviews) that's pure dead weight — the full text already
        # lives in session.state / on disk and the LLM doesn't re-read it
        # from context anyway. Tools that benefit from the model "skimming"
        # (search_papers result list, web reads) opt into a larger cap.
        DEFAULT_OBS_CHARS = 2500
        cap = tool.obs_chars or DEFAULT_OBS_CHARS
        if len(observation) > cap:
            observation = observation[:cap] + f"\n\n... (truncated, {len(observation)} chars total — full result on disk / in session state)"

        nudge = await self._check_plan_consistency(tool_name)
        if nudge:
            observation = (observation or "") + nudge

        return observation

    # ── Per-user token budget ────────────────────────────────────────────────

    async def _check_user_token_budget(self) -> AgentResult | None:
        """Return an AgentResult that ends the run when the user has exhausted
        their plan's token allowance. None means we're still within budget.

        Replaces the old iteration cap as the primary stop signal. Iteration
        caps couldn't tell apart "user paid for a long run" from "agent is
        stuck in a loop" — both hit the same cliff. Token budget aligns the
        stop signal with what's actually billed: a free user gets ~100k
        tokens of work per session, a pro user gets ~1M, etc.

        Called once per iteration. Reads DB. Fire-and-forget on any error —
        we never want a transient DB blip to kill the agent.
        """
        user_id = (self.session.user or {}).get("user_id") or ""
        if not user_id:
            return None

        # BYOK escape hatch: when the user is on their own provider keys, the
        # LLM spend hits their account, not ours — our platform-side token
        # budget is irrelevant. Skip the check entirely so they're never told
        # "token limit exceeded" for tokens we didn't pay for.
        try:
            from core.byok_context import get_byok
            byok = get_byok()
            if byok is not None and byok.is_active():
                return None
        except Exception:
            pass

        try:
            from core.database import get_user_usage
            usage = await get_user_usage(user_id)
        except Exception as e:
            log.warning("agent.budget_check_failed", agent=self.name, error=str(e))
            return None

        limit = int(usage.get("tokens_limit") or 0)
        used = int(usage.get("tokens_used") or 0)
        # tokens_limit == 0 means "no limit configured" — never stop on budget.
        if limit <= 0 or used < limit:
            return None

        log.info(
            "agent.token_budget_exhausted",
            agent=self.name,
            user_id=user_id,
            tokens_used=used,
            tokens_limit=limit,
        )

        # Surface the last assistant text we produced (if any) so the user
        # sees the partial answer instead of an opaque "limit hit". The
        # specific recent-text snapshot is best-effort — falls back to a
        # plain message if we have nothing buffered.
        last_text = (self.session.state.get("_last_agent_text") or "").strip()
        msg = (
            f"Token limit exceeded. "
            "I'm stopping here so you don't get billed for more."
        )
        if last_text:
            msg += f"\n\nHere's the last thing I had ready before stopping:\n\n{last_text}"
        else:
            msg += " I didn't have a partial answer to hand back yet — upgrade your plan or try again next cycle."

        try:
            await self.session.send_thought(self.name, msg)
        except Exception:
            pass

        return AgentResult(output={"text": msg, "token_limit_exhausted": True})

    def _chat_turn_count(self) -> int:
        """Return the number of user/assistant pairs in the current chat.

        Used by the context-meter blending (turn-count signal). Reads the
        Redis-backed chat history capped at 100 entries — only counts user
        messages since each user message implies a paired assistant reply.
        """
        try:
            hist = self.session.store.load_chat_history(max_turns=100)
            return sum(1 for t in hist if (t.get("role") == "user"))
        except Exception:
            return 0

    # ── Context-usage meter + compaction trigger ─────────────────────────────

    async def _after_llm_usage(
        self, input_tokens: int, output_tokens: int, model: str,
    ) -> None:
        """Publish a context_usage event and run compaction if we're over
        threshold. Called from both the OpenAI and Anthropic paths after
        every LLM call. Fire-and-forget — never raises.

        Denominator is the EFFECTIVE context ceiling (research-backed
        reasoning-quality limit), not the advertised max. The advertised
        max would put the auto-compact line at ~750K for Sonnet 4.6, well
        inside the lost-in-the-middle / context-rot zone — by then the
        model has already started ignoring earlier instructions. Using the
        effective limit keeps us in the band where reasoning still works.
        """
        from utils.llm_utils import (
            COMPACT_AT_FRACTION,
            effective_context_limit_for_model,
        )
        from utils.compaction import KEEP_RECENT_TURNS

        used = int(input_tokens or 0)
        if used <= 0:
            return

        limit = effective_context_limit_for_model(model)

        # Turn-count meter: even when token usage is far below the model's
        # context ceiling, the UI should reflect "compaction is imminent"
        # once the conversation has grown past KEEP_RECENT_TURNS. We
        # blend a turn-count-derived percentage with the token-based one
        # and pick whichever is higher so the ring fills smoothly as a
        # chat lengthens. At KEEP_RECENT_TURNS the turn meter reads
        # COMPACT_AT_FRACTION (matches when compaction would trigger).
        try:
            turn_count = self._chat_turn_count()
        except Exception:
            turn_count = 0
        turn_pct_used = 0
        if turn_count > 0:
            # Linear ramp: 0 turns = 0%, KEEP_RECENT_TURNS turns =
            # COMPACT_AT_FRACTION * 100%, capped at 100% beyond.
            turn_pct = min(
                1.0,
                (turn_count / max(1, KEEP_RECENT_TURNS)) * COMPACT_AT_FRACTION,
            )
            turn_pct_used = int(turn_pct * limit)
        # Use the larger of the two signals as the visible "tokens_used"
        # so the ring shows whichever cap is closer (turns or tokens).
        meter_used = max(used, turn_pct_used)

        try:
            await self.session.send_context_usage(
                tokens_used=meter_used, tokens_limit=limit,
            )
        except Exception:
            pass

        # Token-based intra-loop compaction: fires within a single ReACT
        # iteration when the agent's tool calls have ballooned the prompt
        # past COMPACT_AT_FRACTION of the effective ceiling. This is the
        # fallback for runaway loops; the primary turn-count compaction
        # runs in pipeline.run_pipeline before this agent ever loads.
        if used >= int(limit * COMPACT_AT_FRACTION):
            last_at = int(self.session.state.get("history_summary_at_tokens", 0) or 0)
            if used - last_at < 10_000:
                return
            try:
                await self.session.send_context_usage(
                    tokens_used=meter_used, tokens_limit=limit, compacting=True,
                )
                from utils.compaction import compact_history
                summary = await compact_history(self.session)
                if summary:
                    self.session.state["history_summary_at_tokens"] = used
                    # Post-compaction estimate: summary + recent turns.
                    estimate = max(2_000, len(summary) // 4 + 4_000)
                    await self.session.send_context_usage(
                        tokens_used=estimate, tokens_limit=limit,
                    )
            except Exception:
                pass

    # ── OpenAI loop ──────────────────────────────────────────────────────────

    async def _run_openai(self, task: str) -> AgentResult:
        import asyncio
        # Resolve once: per-agent override wins, otherwise the module default.
        model_id = self.model_id or GENERAL_MODEL

        system_prompt = self._build_system_prompt()
        tools_schema = self._openai_tools()

        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        # Pinned original problem — survives every compaction so the model
        # can re-anchor on the user's actual goal regardless of summary
        # drift. Cheap (~30-200 tokens) and only emitted when set.
        if self._original_problem:
            messages.append({
                "role": "system",
                "content": (
                    "The user's original problem statement (pinned across "
                    f"the whole conversation):\n{self._original_problem}"
                ),
            })
        # Compaction summary — covers everything older than the last few
        # turns. Folded in as a system note before the prior turns so the
        # model treats it as background, not as a user message.
        if self._history_summary:
            messages.append({
                "role": "system",
                "content": f"Summary of older turns:\n{self._history_summary}",
            })
        for turn in self._history_turns:
            role = turn.get("role")
            content = (turn.get("content") or "").strip()
            if not content or role not in ("user", "assistant"):
                continue
            messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": task})

        for i in range(self.max_iterations):
            # Check cancellation before each LLM call
            if self.session.store.is_cancelled():
                log.info("agent.cancelled", agent=self.name)
                return AgentResult(output="Pipeline stopped by user.", error="")

            # Stamp the Portkey trace metadata with this agent + iteration so
            # the dashboard can filter calls by which agent made them. trace_id
            # itself was bound in pipeline_job at session-id; this only adds
            # the per-call fields.
            from core.portkey_context import push_metadata
            push_metadata(agent=self.name, iteration=i)

            # Per-user token budget — primary stop signal. Iteration cap is
            # only a safety net for users with unlimited budgets. Polled every
            # 3rd iteration to keep DB load bounded; the worst-case overrun
            # is ~3 LLM calls past the limit, which is fine for billing.
            if i == 0 or i % 3 == 0:
                budget_exit = await self._check_user_token_budget()
                if budget_exit is not None:
                    return budget_exit

            # Intra-agent compaction (OpenAI variant). We can't drop middle
            # messages — OpenAI rejects orphan tool_call/tool_result pairs —
            # but we CAN shrink any oversized observations in place. With the
            # new per-tool obs_chars caps most observations are already small,
            # so this is mostly a backstop for the rare 5-10K-char result
            # that slipped through.
            if i > 0 and i % self.compaction_interval == 0:
                shrunk = self._truncate_observations_in_place(
                    messages, self.compaction_obs_limit,
                )
                if shrunk:
                    log.info(
                        "agent.shrunk_obs",
                        agent=self.name,
                        iteration=i,
                        msgs_shrunk=shrunk,
                    )

            # Stub older replays of heavy tool results (e.g. search_papers_v2
            # paper shortlists). Runs every iteration so the model sees the
            # full result on iter+1 (the one that reasons on it) and a tiny
            # pointer on every iter after that. Full data still lives on
            # disk at .noteweave/papers_found.md.
            if i > 0:
                stubbed = self._stub_old_tool_replays(messages, keep_recent=1)
                if stubbed:
                    log.info(
                        "agent.stubbed_old_tool_results",
                        agent=self.name,
                        iteration=i,
                        msgs_stubbed=stubbed,
                    )

            # Plan-mode: force the first turn to call `plan` until a plan exists.
            # Gate on `enable_plan` — agents without the `plan` tool registered
            # (e.g. orchestrator) would otherwise 400 with "no function named
            # 'plan' was specified in the 'functions' parameter".
            try:
                force_plan = (
                    self.enable_plan
                    and self.session.get_mode() == "plan"
                    and not self.session.store.get_plan()
                )
            except Exception:
                force_plan = False
            tool_choice = (
                {"type": "function", "function": {"name": "plan"}}
                if force_plan
                else "auto"
            )

            # ── Streaming request via the unified LLM client ─────────────
            # LLM.stream_with_tools encapsulates: Portkey headers, BYOK key
            # resolution, retry-on-connect, mid-stream cancellation (via the
            # cancel_check predicate), text-delta callback (send_stream),
            # tool_call buffering, usage capture. It returns a ToolStreamResult
            # with .text, .tool_uses (id/name/input), .stop_reason, .usage,
            # .cancelled, .elapsed_ms.
            from services.llm.client import LLM

            self._reset_stream_scrubber()
            async def _on_text(delta: str) -> None:
                if self.suppress_text_stream:
                    return
                try:
                    cleaned = self._scrub_stream_delta(delta)
                    if cleaned:
                        await self.session.send_stream(self.name, cleaned)
                except Exception:
                    pass

            llm_started = time.monotonic()
            messages_tail_for_log = [m for m in messages if m.get("role") != "system"]
            _dump_llm_io(
                agent=self.name,
                provider="openai",
                model=model_id,
                iteration=i,
                session_id=getattr(self.session, "session_id", "") or "",
                system_prompt=system_prompt,
                messages_tail=messages_tail_for_log,
                phase="request",
            )
            try:
                tsr = await LLM(model_id, temperature=0.7).stream_with_tools(
                    system=system_prompt,
                    # stream_with_tools prepends system itself for OpenAI,
                    # so feed it our message tail (everything after system).
                    messages=messages_tail_for_log,
                    tools=tools_schema,
                    tool_choice=tool_choice,
                    on_text_chunk=_on_text,
                    cancel_check=lambda: self.session.store.is_cancelled(),
                    reasoning_effort=self.reasoning_effort,
                    label=f"agent:{self.name}",
                )
            except Exception as e:
                _dump_llm_io(
                    agent=self.name, provider="openai", model=model_id, iteration=i,
                    session_id=getattr(self.session, "session_id", "") or "",
                    system_prompt="", messages_tail=[],
                    phase="response", error=str(e),
                )
                # The helper has already retried — surface failure.
                raise
            _dump_llm_io(
                agent=self.name,
                provider="openai",
                model=model_id,
                iteration=i,
                session_id=getattr(self.session, "session_id", "") or "",
                system_prompt="",
                messages_tail=[],
                response_text=tsr.text or "",
                tool_uses=[
                    {"name": tu.get("name"), "input": tu.get("input")}
                    for tu in (tsr.tool_uses or [])
                ],
                phase="response",
            )

            # Flush any partial trailing text the scrubber held back
            # waiting for a newline.
            try:
                tail = self._flush_stream_scrubber()
                if tail and not self.suppress_text_stream:
                    await self.session.send_stream(self.name, tail)
            except Exception:
                pass

            if tsr.cancelled:
                log.info("agent.stream_cancelled", agent=self.name, provider="openai")
                return AgentResult(output="Pipeline stopped by user.", error="")

            accumulated_content = tsr.text
            finish_reason = tsr.stop_reason or None
            # Map back to the (idx → slot) shape the rest of the loop expects.
            accumulated_tool_calls: dict[int, dict] = {}
            for idx, tu in enumerate(tsr.tool_uses):
                accumulated_tool_calls[idx] = {
                    "id": tu["id"],
                    "name": tu["name"],
                    "arguments": json.dumps(tu["input"]) if tu["input"] else "{}",
                }
            # Reassemble a usage-like object for the downstream logger.
            class _UsageView:
                def __init__(self, d):
                    self.prompt_tokens = d.get("prompt_tokens")
                    self.completion_tokens = d.get("completion_tokens")
                    self.total_tokens = d.get("total_tokens")
            usage_data = _UsageView(tsr.usage) if any(tsr.usage.values()) else None

            llm_ms = tsr.elapsed_ms

            # Log token usage (include_usage gives us a final usage chunk).
            # NOTE: `log_token_usage` is NOT called here — `LLM.stream_with_tools`
            # already writes the row to `token_usage` via `_record_usage_obj`
            # (which passes `from_stream_internal=True`). Calling
            # `log_token_usage` again here previously produced a duplicate
            # row 20-30 ms after the first one for every agent-loop LLM
            # call, doubling users' billed tokens (incident 2026-05-19).
            if usage_data:
                from services.llm import record_llm_usage
                in_t = getattr(usage_data, "prompt_tokens", 0) or 0
                out_t = getattr(usage_data, "completion_tokens", 0) or 0
                tot_t = getattr(usage_data, "total_tokens", None)
                # Per-session JSONL trail for cost analysis. No-op when
                # _usage_ctx isn't set (e.g. unit tests, scripts that
                # invoke the agent loop outside the pipeline_job entrypoint).
                # Does NOT carry `from_stream_internal=True`, so it stays
                # out of the Postgres write path — the client's record
                # call (above, inside stream_with_tools) is the one that
                # hits the dashboard.
                record_llm_usage(
                    provider="openai",
                    model=model_id,
                    label=f"agent:{self.name}",
                    prompt_tokens=in_t,
                    completion_tokens=out_t,
                    total_tokens=tot_t if tot_t is not None else (in_t + out_t),
                    elapsed_s=round(llm_ms / 1000.0, 3),
                    extra={"agent": self.name, "iteration": i, "streamed": True},
                )
                await self._after_llm_usage(in_t, out_t, model_id)
                log.info(
                    "llm.call",
                    agent=self.name,
                    provider="openai",
                    model=model_id,
                    input_tokens=in_t,
                    output_tokens=out_t,
                    duration_ms=llm_ms,
                    iteration=i,
                    streamed=True,
                )
            else:
                log.info("llm.call", agent=self.name, provider="openai", model=model_id, duration_ms=llm_ms, iteration=i, streamed=True)

            # Materialize the streamed result into the shape the rest of the
            # loop expects (mirrors the old non-streaming response).
            tool_calls_out: list[dict] = []
            for idx in sorted(accumulated_tool_calls.keys()):
                slot = accumulated_tool_calls[idx]
                if not slot.get("id") or not slot.get("name"):
                    continue
                tool_calls_out.append({
                    "id": slot["id"],
                    "type": "function",
                    "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
                })

            assistant_msg: dict = {"role": "assistant", "content": accumulated_content or ""}
            if tool_calls_out:
                assistant_msg["tool_calls"] = tool_calls_out
            messages.append(assistant_msg)

            # Build a tiny object that looks like the old `choice.message`
            # for the downstream branches that reference .tool_calls / finish.
            class _ToolCallView:
                def __init__(self, d):
                    self.id = d["id"]
                    self.function = type("_F", (), {
                        "name": d["function"]["name"],
                        "arguments": d["function"]["arguments"],
                    })
            message = type("_M", (), {
                "content": accumulated_content,
                "tool_calls": [_ToolCallView(tc) for tc in tool_calls_out] or None,
            })
            choice = type("_C", (), {"finish_reason": finish_reason, "message": message})

            if not message.tool_calls:
                if choice.finish_reason == "stop":
                    # Validate before allowing stop
                    rejection = self._validate_finish()
                    if rejection:
                        messages.append({"role": "user", "content": rejection})
                        continue
                    result = {"text": message.content or ""}
                    await self._save_stage_context(result)
                    return AgentResult(output=result)
                continue

            # If the LLM batched ask_user / ask_user_batch with action tools
            # in one response, run only the user-question tool and reject the
            # siblings. Otherwise the sibling tools (e.g. search_papers) would
            # execute with arguments the LLM generated *before* the user
            # answered — classic race.
            _ASK_TOOLS = {"ask_user", "ask_user_batch"}
            ask_tool_call = next((c for c in message.tool_calls if c.function.name in _ASK_TOOLS), None)
            has_ask = ask_tool_call is not None
            siblings_rejected = has_ask and len(message.tool_calls) > 1
            ask_tool_name = ask_tool_call.function.name if ask_tool_call else ""

            # Track non-finish terminal tools that fired this iteration so
            # we can exit AFTER running everything in the batch (vs `finish`
            # which short-circuits inside the loop). See class docstring on
            # `terminal_tools`.
            terminal_fired: list[tuple[str, str]] = []  # [(tool_name, observation)]

            # Single-call-per-turn guardrail. Each tool name listed here
            # may execute at most once per assistant message; subsequent
            # parallel calls with the same name are rejected with a
            # tool_result telling the LLM to re-call next iteration.
            # Pairs with the prompt rule for search_papers_v2 — 3 parallel
            # fan-outs were inflating context by ~60k chars per turn.
            _SINGLE_PER_TURN = {"search_papers_v2"}
            single_fired: set[str] = set()

            for tc in message.tool_calls:
                tool_name = tc.function.name
                try:
                    tool_args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_args = {}

                if siblings_rejected and tool_name not in _ASK_TOOLS:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": (
                            f"Skipped: you called {ask_tool_name} in the same turn. "
                            "Wait for the user's answer, then re-plan this tool call "
                            "with the arguments their answer implies."
                        ),
                    })
                    continue

                if tool_name in _SINGLE_PER_TURN:
                    if tool_name in single_fired:
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": (
                                f"Skipped: {tool_name} may only be called once per "
                                "turn. The first call this turn already ran — review "
                                "its result, then call again in a later iteration "
                                "with a different query if you need broader coverage."
                            ),
                        })
                        continue
                    single_fired.add(tool_name)

                if tool_name == "finish":
                    rejection = self._validate_finish()
                    if rejection:
                        messages.append({"role": "tool", "tool_call_id": tc.id, "content": rejection})
                        continue
                    result = tool_args.get("result", tool_args)
                    await self._save_stage_context(result)
                    return AgentResult(output=result)

                observation = await self._execute_tool(tool_name, tool_args)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": observation})

                # `finish` already returned above; here we record OTHER
                # terminal-marked tools (e.g. `chat`) so the iteration can
                # finish out (running any siblings the LLM batched) before
                # we exit. Only the LAST one's observation goes into the
                # AgentResult — the multi-chat case is exotic, the simple
                # one-chat case is what actually happens.
                if tool_name in self.terminal_tools and tool_name != "finish":
                    terminal_fired.append((tool_name, observation))

            if terminal_fired:
                last_name, last_obs = terminal_fired[-1]
                log.info(
                    "agent.terminal_tool",
                    agent=self.name,
                    tool=last_name,
                    iteration=i,
                )
                result = {"text": last_obs, "terminal_tool": last_name}
                await self._save_stage_context(result)
                return AgentResult(output=result)

        # Safety-cap reached. Token budget is the primary stop — this only
        # fires for unlimited-quota users in a runaway loop. Log loudly but
        # don't surface as a user-facing error.
        log.warning(
            "agent.safety_cap_reached",
            agent=self.name,
            iterations=self.max_iterations,
        )
        return AgentResult(
            output={"text": f"Agent {self.name} reached its internal safety cap ({self.max_iterations} iterations) without finishing. This is rare — please report this if it keeps happening."},
        )

    def _validate_finish(self) -> str | None:
        """Override in subclass to reject premature finish. Return error string to reject, None to accept."""
        return None

    # ── Anthropic loop ───────────────────────────────────────────────────────

    # Compact the messages list in-place every N iterations.
    # Each iteration appends 2 messages (assistant + tool_results), so
    # compaction_interval=10 means compact after 20 new messages.
    compaction_interval: int = 10
    # How many recent messages to keep after compaction (even number).
    compaction_window: int = 20

    # Observations inside the kept window are truncated to this length.
    # Older observations (dropped messages) are gone entirely.
    compaction_obs_limit: int = 1500

    @staticmethod
    def _truncate_tool_results(msg: dict, limit: int) -> dict:
        """Return a copy of a tool_results user-message with observations truncated.

        Handles both message shapes:
          - Anthropic: user-role with content=[{"type":"tool_result", ...}, ...]
          - OpenAI:    role="tool" with content=str
        """
        # OpenAI shape: role="tool" with a plain string content.
        if msg.get("role") == "tool" and isinstance(msg.get("content"), str):
            obs = msg["content"]
            if len(obs) > limit:
                return {**msg, "content": obs[:limit] + f"\n…[truncated, {len(obs)} chars]"}
            return msg
        # Anthropic shape: content is a list of blocks.
        content = msg.get("content")
        if not isinstance(content, list):
            return msg
        new_content = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                obs = block.get("content", "")
                if isinstance(obs, str) and len(obs) > limit:
                    block = {**block, "content": obs[:limit] + f"\n…[truncated, {len(obs)} chars]"}
            new_content.append(block)
        return {**msg, "content": new_content}

    def _compact_messages(self, messages: list[dict], window: int) -> list[dict]:
        """Drop middle turns, keep messages[0] + last `window` messages.

        Anthropic-only: this rewrites messages[0] (the original task) +
        a synthetic [N earlier messages compacted] block + the tail.
        Within the kept window, tool observations are also truncated to
        `compaction_obs_limit` chars so large bash/log reads don't persist
        at full size across many iterations.
        """
        if len(messages) <= window + 1:
            tail = messages[1:]
        else:
            dropped = len(messages) - 1 - window
            summary = {
                "role": "user",
                "content": [{
                    "type": "text",
                    "text": f"[{dropped} earlier message(s) compacted to save memory]",
                }],
            }
            tail = [summary] + messages[-window:]

        trimmed_tail = [
            self._truncate_tool_results(m, self.compaction_obs_limit)
            if m.get("role") == "user" else m
            for m in tail
        ]
        return [messages[0]] + trimmed_tail

    def _truncate_observations_in_place(self, messages: list[dict], limit: int) -> int:
        """Walk the messages list and shrink any oversized tool observations
        in place. Returns the number of messages that got truncated.

        Used by the OpenAI loop, where dropping middle messages risks
        orphaning tool_call/tool_result pairs (OpenAI rejects either side
        without its match). Truncating in-place is safe — message count
        and pairing are preserved, only the observation strings shrink.
        """
        n_truncated = 0
        for i, m in enumerate(messages):
            new = self._truncate_tool_results(m, limit)
            if new is not m:
                messages[i] = new
                n_truncated += 1
        return n_truncated

    # Tool-results whose full body is heavy but uninteresting after the
    # iteration immediately following their emission. After 1 round of
    # ReACT reasoning on them, the LLM has already extracted what it
    # needs — replaying the full body forever just inflates context.
    # The stub points the model at the on-disk artifact so nothing is
    # actually lost.
    _STUBBABLE_TOOLS: dict[str, str] = {
        "search_papers_v2": (
            "[search_papers_v2 result aged out of context — full shortlist "
            "preserved in `.noteweave/papers_found.md`; read it if you need "
            "the paper rows again.]"
        ),
    }

    def _stub_old_tool_replays(self, messages: list[dict], keep_recent: int = 1) -> int:
        """Replace the body of older heavy tool-results with a one-line
        pointer to the on-disk artifact.

        Only tool-call ids whose tool name is in `_STUBBABLE_TOOLS` are
        eligible. The most recent `keep_recent` matches are left untouched
        so the LLM still sees the full result for the iteration that
        immediately follows the tool call. Returns the number of
        tool-result blocks rewritten.

        Handles both message shapes:
          - OpenAI:    role="tool" with content=str, tool_call_id=...
          - Anthropic: role="user" with content=[{"type":"tool_result",
                       "tool_use_id":..., "content":str}, ...]
        Same agent class can be routed to either provider at runtime via
        session model_overrides, so this must work for both.
        """
        # Pass 1 — map tool-call id → tool name, scanning both shapes.
        id_to_name: dict[str, str] = {}
        for m in messages:
            # OpenAI assistant: tool_calls list with .function.name
            if m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    tcid = tc.get("id")
                    fn = (tc.get("function") or {}).get("name")
                    if tcid and fn:
                        id_to_name[tcid] = fn
                # Anthropic assistant: content blocks with type=tool_use
                content = m.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            bid = block.get("id")
                            bname = block.get("name")
                            if bid and bname:
                                id_to_name[bid] = bname

        # Pass 2 — collect every stubbable tool-result occurrence, in order.
        # For OpenAI we identify by message index; for Anthropic by
        # (message index, block index) since one user message can hold
        # several tool_result blocks (parallel tool calls).
        eligible: list[tuple[int, int | None, str]] = []  # (msg_i, block_i, tool_name)
        for i, m in enumerate(messages):
            # OpenAI shape
            if m.get("role") == "tool":
                name = id_to_name.get(m.get("tool_call_id") or "")
                if name in self._STUBBABLE_TOOLS:
                    eligible.append((i, None, name))
                continue
            # Anthropic shape: user message with list content carrying tool_result blocks
            if m.get("role") == "user":
                content = m.get("content")
                if isinstance(content, list):
                    for j, block in enumerate(content):
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            name = id_to_name.get(block.get("tool_use_id") or "")
                            if name in self._STUBBABLE_TOOLS:
                                eligible.append((i, j, name))

        # Keep the last `keep_recent`; stub everything before.
        to_stub = eligible[:-keep_recent] if keep_recent > 0 else eligible
        n = 0
        for i, j, name in to_stub:
            stub = self._STUBBABLE_TOOLS[name]
            m = messages[i]
            if j is None:
                # OpenAI tool message
                if m.get("content") == stub:
                    continue
                messages[i] = {**m, "content": stub}
                n += 1
            else:
                # Anthropic tool_result block inside a user message — rebuild
                # the content list with the target block's content swapped.
                content = m.get("content") or []
                if not isinstance(content, list) or j >= len(content):
                    continue
                block = content[j]
                if not isinstance(block, dict) or block.get("content") == stub:
                    continue
                new_content = list(content)
                new_content[j] = {**block, "content": stub}
                messages[i] = {**m, "content": new_content}
                n += 1
        return n

    async def _run_anthropic(self, task: str) -> AgentResult:
        import asyncio
        # Per-agent override wins, otherwise default Sonnet 4.6.
        model_id = self.model_id or CODING_MODEL

        system_prompt = self._build_system_prompt()
        # Pinned context (original problem + compaction summary) goes into
        # the top-level system kwarg rather than the messages list — Anthropic
        # accepts a single system string and keeping these out of `messages`
        # preserves clean user/assistant alternation. Both are optional; only
        # included when set.
        if self._original_problem:
            system_prompt = (
                system_prompt
                + "\n\n## The user's original problem (pinned across the conversation)\n"
                + self._original_problem
            )
        if self._history_summary:
            system_prompt = (
                system_prompt
                + "\n\n## Summary of older turns\n"
                + self._history_summary
            )
        tools_schema = self._anthropic_tools()

        # Seed messages with prior turns for true multi-turn alternation.
        # Anthropic requires alternating user/assistant; the pipeline's
        # _build_history_context already preserves that order.
        messages: list[dict] = []
        for turn in self._history_turns:
            role = turn.get("role")
            content = (turn.get("content") or "").strip()
            if not content or role not in ("user", "assistant"):
                continue
            # If the last seeded message has the same role as this turn,
            # collapse — Anthropic rejects consecutive same-role messages.
            if messages and messages[-1]["role"] == role:
                last_text = messages[-1]["content"][0]["text"]
                messages[-1]["content"][0]["text"] = last_text + "\n\n" + content
                continue
            messages.append({
                "role": role,
                "content": [{"type": "text", "text": content}],
            })
        # Append the current task as a plain string (matches the existing
        # pattern; the iteration loop appends string-content user messages
        # for tool rejections too). If the last seeded message is also user,
        # collapse to keep alternation valid.
        if messages and messages[-1]["role"] == "user":
            last = messages[-1]
            last_text = last["content"][0]["text"] if isinstance(last["content"], list) else last["content"]
            messages[-1] = {"role": "user", "content": last_text + "\n\n" + task}
        else:
            messages.append({"role": "user", "content": task})


        for i in range(self.max_iterations):
            # Check cancellation before each LLM call
            if self.session.store.is_cancelled():
                log.info("agent.cancelled", agent=self.name)
                return AgentResult(output="Pipeline stopped by user.", error="")

            # Tag Portkey metadata with this agent + iteration so the
            # dashboard can filter Claude calls by which agent made them.
            from core.portkey_context import push_metadata
            push_metadata(agent=self.name, iteration=i)

            # Per-user token budget — primary stop signal. Iteration cap is
            # only a safety net for users with unlimited budgets. Polled every
            # 3rd iteration to keep DB load bounded.
            if i == 0 or i % 3 == 0:
                budget_exit = await self._check_user_token_budget()
                if budget_exit is not None:
                    return budget_exit

            # Compact in-place every compaction_interval iterations
            if i > 0 and i % self.compaction_interval == 0:
                before = len(messages)
                messages = self._compact_messages(messages, self.compaction_window)
                if len(messages) < before:
                    log.info(
                        "agent.compacted",
                        agent=self.name,
                        iteration=i,
                        before=before,
                        after=len(messages),
                    )

            # Stub older replays of heavy tool results (e.g. search_papers_v2).
            # Mirrors the OpenAI path — full result visible on iter+1, then
            # collapses to a one-line pointer to the on-disk artifact.
            # Required here too: session model_overrides can flip exploration
            # (and any agent) from OpenAI to Claude at runtime.
            if i > 0:
                stubbed = self._stub_old_tool_replays(messages, keep_recent=1)
                if stubbed:
                    log.info(
                        "agent.stubbed_old_tool_results",
                        agent=self.name,
                        iteration=i,
                        msgs_stubbed=stubbed,
                    )

            # Plan-mode: force the first turn to call `plan` until a plan exists.
            # Gate on `enable_plan` — agents without the `plan` tool registered
            # (e.g. orchestrator) would otherwise be sent a tool_choice for a
            # tool that isn't in the request's tools list.
            try:
                force_plan = (
                    self.enable_plan
                    and self.session.get_mode() == "plan"
                    and not self.session.store.get_plan()
                )
            except Exception:
                force_plan = False
            tool_choice = (
                {"type": "tool", "name": "plan"}
                if force_plan
                else {"type": "auto"}
            )

            # ── Streaming request via the unified LLM client ─────────────
            # LLM.stream_with_tools handles Portkey routing, BYOK keys,
            # retry-on-connect, mid-stream cancellation, and live text
            # callbacks. Anthropic's content blocks (text + tool_use) come
            # back fully parsed as `tool_uses` items; we rebuild the local
            # `assistant_content` list in the shape the downstream loop
            # already expects.
            from services.llm.client import LLM

            self._reset_stream_scrubber()
            async def _on_text_anth(delta: str) -> None:
                if self.suppress_text_stream:
                    return
                try:
                    cleaned = self._scrub_stream_delta(delta)
                    if cleaned:
                        await self.session.send_stream(self.name, cleaned)
                except Exception:
                    pass

            llm_started = time.monotonic()
            _dump_llm_io(
                agent=self.name,
                provider="anthropic",
                model=model_id,
                iteration=i,
                session_id=getattr(self.session, "session_id", "") or "",
                system_prompt=system_prompt,
                messages_tail=messages,
                phase="request",
            )
            tsr = await LLM(model_id, temperature=0.7, max_tokens=16384).stream_with_tools(
                system=system_prompt,
                messages=messages,
                tools=tools_schema,
                tool_choice=tool_choice,
                on_text_chunk=_on_text_anth,
                cancel_check=lambda: self.session.store.is_cancelled(),
                label=f"agent:{self.name}",
            )
            _dump_llm_io(
                agent=self.name,
                provider="anthropic",
                model=model_id,
                iteration=i,
                session_id=getattr(self.session, "session_id", "") or "",
                system_prompt="",
                messages_tail=[],
                response_text=tsr.text or "",
                tool_uses=[
                    {"name": tu.get("name"), "input": tu.get("input")}
                    for tu in (tsr.tool_uses or [])
                ],
                phase="response",
            )
            # Flush any partial trailing text held by the scrubber.
            try:
                tail = self._flush_stream_scrubber()
                if tail and not self.suppress_text_stream:
                    await self.session.send_stream(self.name, tail)
            except Exception:
                pass
            if tsr.cancelled:
                log.info("agent.stream_cancelled", agent=self.name, provider="anthropic")
                return AgentResult(output="Pipeline stopped by user.", error="")

            # Reconstruct assistant_content in Anthropic's block shape so the
            # tool-execution branch below can keep iterating it the same way.
            assistant_content: list[dict] = []
            if tsr.text:
                assistant_content.append({"type": "text", "text": tsr.text})
            # `tool_uses` here is a plain list of {id, name, input} dicts —
            # downstream code reads tu.id / tu.name / tu.input, so we wrap
            # each as a SimpleNamespace.
            from types import SimpleNamespace
            tool_uses: list = []
            for tu in tsr.tool_uses:
                assistant_content.append({
                    "type": "tool_use",
                    "id": tu["id"],
                    "name": tu["name"],
                    "input": tu["input"],
                })
                tool_uses.append(SimpleNamespace(id=tu["id"], name=tu["name"], input=tu["input"]))
            stop_reason = tsr.stop_reason
            input_tokens = tsr.usage.get("prompt_tokens") or 0
            output_tokens = tsr.usage.get("completion_tokens") or 0
            llm_ms = tsr.elapsed_ms

            # Log token usage. `LLM.stream_with_tools` (Anthropic branch)
            # already writes to `token_usage` via `_record_anthropic_usage`
            # (which passes `from_stream_internal=True`) — we don't call
            # `log_token_usage` again here. See the OpenAI branch comment
            # above for the dedup-bug history.
            if input_tokens or output_tokens:
                from services.llm import record_llm_usage
                # Per-session JSONL trail for cost analysis (mirrors the
                # OpenAI branch above). No-op outside the pipeline_job
                # entrypoint where set_usage_context isn't called.
                record_llm_usage(
                    provider="anthropic",
                    model=model_id,
                    label=f"agent:{self.name}",
                    prompt_tokens=input_tokens,
                    completion_tokens=output_tokens,
                    total_tokens=input_tokens + output_tokens,
                    elapsed_s=round(llm_ms / 1000.0, 3),
                    extra={"agent": self.name, "iteration": i, "streamed": True},
                )
                await self._after_llm_usage(input_tokens, output_tokens, model_id)
                log.info(
                    "llm.call",
                    agent=self.name,
                    provider="anthropic",
                    model=model_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration_ms=llm_ms,
                    iteration=i,
                    streamed=True,
                )
            else:
                log.info("llm.call", agent=self.name, provider="anthropic", model=model_id, duration_ms=llm_ms, iteration=i, streamed=True)

            messages.append({"role": "assistant", "content": assistant_content})

            # No tool calls — model is done
            if not tool_uses:
                if stop_reason == "end_turn":
                    rejection = self._validate_finish()
                    if rejection:
                        messages.append({"role": "user", "content": [{"type": "text", "text": rejection}]})
                        continue
                    text = "".join(b["text"] for b in assistant_content if b.get("type") == "text" and b.get("text"))
                    result = {"text": text}
                    await self._save_stage_context(result)
                    return AgentResult(output=result)
                continue

            # Reject siblings when ask_user / ask_user_batch is batched with
            # action tools — see the equivalent block in _run_openai.
            _ASK_TOOLS_A = {"ask_user", "ask_user_batch"}
            ask_block = next((b for b in tool_uses if b.name in _ASK_TOOLS_A), None)
            has_ask = ask_block is not None
            siblings_rejected = has_ask and len(tool_uses) > 1
            ask_tool_name = ask_block.name if ask_block else ""

            # Process tool calls
            tool_results = []
            terminal_fired: list[tuple[str, str]] = []  # mirrors the OpenAI branch
            # Single-call-per-turn guardrail — mirrors _run_openai.
            _SINGLE_PER_TURN_A = {"search_papers_v2"}
            single_fired_a: set[str] = set()
            for block in tool_uses:
                tool_name = block.name
                tool_args = block.input or {}

                if siblings_rejected and tool_name not in _ASK_TOOLS_A:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": (
                            f"Skipped: you called {ask_tool_name} in the same turn. "
                            "Wait for the user's answer, then re-plan this tool call "
                            "with the arguments their answer implies."
                        ),
                    })
                    continue

                if tool_name in _SINGLE_PER_TURN_A:
                    if tool_name in single_fired_a:
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": (
                                f"Skipped: {tool_name} may only be called once per "
                                "turn. The first call this turn already ran — review "
                                "its result, then call again in a later iteration "
                                "with a different query if you need broader coverage."
                            ),
                        })
                        continue
                    single_fired_a.add(tool_name)

                if tool_name == "finish":
                    rejection = self._validate_finish()
                    if rejection:
                        tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": rejection})
                        continue
                    result = tool_args.get("result", tool_args)
                    await self._save_stage_context(result)
                    return AgentResult(output=result)

                observation = await self._execute_tool(tool_name, tool_args)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": observation,
                })

                if tool_name in self.terminal_tools and tool_name != "finish":
                    terminal_fired.append((tool_name, observation))

            messages.append({"role": "user", "content": tool_results})

            if terminal_fired:
                last_name, last_obs = terminal_fired[-1]
                log.info(
                    "agent.terminal_tool",
                    agent=self.name,
                    tool=last_name,
                    iteration=i,
                )
                result = {"text": last_obs, "terminal_tool": last_name}
                await self._save_stage_context(result)
                return AgentResult(output=result)

        # Safety-cap reached. Token budget is the primary stop — this only
        # fires for unlimited-quota users in a runaway loop. Log loudly but
        # don't surface as a user-facing error.
        log.warning(
            "agent.safety_cap_reached",
            agent=self.name,
            iterations=self.max_iterations,
        )
        return AgentResult(
            output={"text": f"Agent {self.name} reached its internal safety cap ({self.max_iterations} iterations) without finishing. This is rare — please report this if it keeps happening."},
        )

    # ── Main entry point ─────────────────────────────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        await self.session.send_agent_switch(self.name, f"Starting {self.name}...")
        log.info("agent.start", agent=self.name, provider=self.llm_provider, task_chars=len(task or ""))
        started = time.monotonic()

        # Multi-turn context, set by pipeline._build_history_context. Read by
        # _build_system_prompt (current-instruction anchor) and by the
        # provider loops (seed messages with real user/assistant alternation
        # instead of one big user blob). All optional — direct sub-agent
        # calls (e.g. orchestrator → exploration) may pass nothing and the
        # loops fall back to a single-user-message prompt.
        ctx = context or {}
        self._history_turns: list[dict] = ctx.get("_history_turns") or []
        self._history_summary: str = (ctx.get("_history_summary") or "").strip()
        self._user_instruction: str = (ctx.get("_user_instruction") or "").strip()
        self._original_problem: str = (ctx.get("_original_problem") or "").strip()

        # Publish the agent's chosen model into a ContextVar so infra helpers
        # (rerank, query_generator, plan_query, chat_title, etc.) called from
        # this agent's call stack inherit it. Falls back to GENERAL/CODING in
        # pick_infra_model when unset.
        from core.byok_context import set_agent_model, reset_agent_model
        _active_model = self.model_id or (CODING_MODEL if self.enable_write_file else GENERAL_MODEL)
        _agent_model_token = set_agent_model(_active_model)
        try:
            if self.llm_provider == "anthropic":
                result = await self._run_anthropic(task)
            else:
                result = await self._run_openai(task)
        except Exception as e:
            log.exception("agent.exception", agent=self.name)
            raise
        finally:
            reset_agent_model(_agent_model_token)
            duration_ms = int((time.monotonic() - started) * 1000)

        log.info(
            "agent.finish",
            agent=self.name,
            duration_ms=duration_ms,
            error=bool(result.error),
        )
        return result

    # ── Helpers ──────────────────────────────────────────────────────────────

    async def _save_stage_context(self, result: dict) -> None:
        if isinstance(result, dict):
            summary = json.dumps(result, indent=2, default=str)[:3000]
        else:
            summary = str(result)[:3000]

        from datetime import datetime
        content = f"<!-- Updated: {datetime.now().isoformat()} -->\n## {self.name.title()} Output\n\n```json\n{summary}\n```"

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": f".noteweave/context_{self.name}.md",
                "content": content,
            })
            await self.session.wait_observation("write_file")
        except Exception:
            pass

    async def _client_tool_call(self, tool: Tool, args: dict) -> str:
        await self.session.send_action(self.name, tool.name, args)
        return await self.session.wait_observation(tool.name, timeout=tool.timeout)
