"""
agents/base.py — ReACT agent base class using native tool calling.

Supports both OpenAI and Anthropic providers via the `llm_provider` class attribute.
Tools are called via the API's function calling mechanism — no text parsing needed.
"""
from __future__ import annotations

import json
import logging
import time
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

    enable_bash: bool = False
    enable_read_file: bool = True
    enable_write_file: bool = False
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

        # Multi-turn context (set in run() if pipeline passed it; defaults
        # here so sub-agents called without context still work).
        self._history_turns: list[dict] = []
        self._history_summary: str = ""
        self._user_instruction: str = ""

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
        if mode == "ask":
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
                    "- In plan mode, you MUST call `plan(...)` first to record a checklist, steps, rationale, "
                    "and the tools you intend to use. After that, execute the plan. Off-plan tool calls will "
                    "receive a nudge to re-plan."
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
            return (
                f"\n\n[plan-nudge] `{tool_name}` was not in your declared plan tools "
                f"({', '.join(expected)[:200]}). If this deviation is intentional, continue; "
                f"otherwise call `plan(...)` again to revise before the next tool call."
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
            f"You've hit your plan's token limit ({used:,} / {limit:,}). "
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

        used = int(input_tokens or 0)
        if used <= 0:
            return

        limit = effective_context_limit_for_model(model)

        # Track session-level rolling input usage. Per-call input counts are
        # not cumulative — each LLM call sees only the prompt sent for that
        # call. We treat the most recent input_tokens as the meter value
        # because that's literally what's sitting in the model's context
        # right now. (After compaction, the next call's input_tokens will
        # drop because the prompt got shorter.)
        try:
            await self.session.send_context_usage(
                tokens_used=used, tokens_limit=limit,
            )
        except Exception:
            pass

        # Trigger compaction when we cross the threshold. Idempotent — the
        # compactor reads current history every time, so if this races with
        # another trigger it just re-summarizes.
        if used >= int(limit * COMPACT_AT_FRACTION):
            # Avoid back-to-back compaction on every call once over threshold —
            # only compact if we've added meaningful new content since the last
            # one (≥10K input tokens).
            last_at = int(self.session.state.get("history_summary_at_tokens", 0) or 0)
            if used - last_at < 10_000:
                return
            try:
                await self.session.send_context_usage(
                    tokens_used=used, tokens_limit=limit, compacting=True,
                )
                from utils.compaction import compact_history
                summary = await compact_history(self.session)
                if summary:
                    self.session.state["history_summary_at_tokens"] = used
                    # After compaction, the meter shows the post-compaction
                    # estimate (summary + 2 recent turns). Best-effort guess
                    # — accurate count comes on the next real LLM call.
                    estimate = max(2_000, len(summary) // 4 + 4_000)
                    await self.session.send_context_usage(
                        tokens_used=estimate, tokens_limit=limit,
                    )
            except Exception:
                pass

    # ── OpenAI loop ──────────────────────────────────────────────────────────

    async def _run_openai(self, task: str) -> AgentResult:
        import asyncio
        from utils.llm_utils import _openai_client, _resolve_key
        # Resolve once: per-agent override wins, otherwise the module default.
        model_id = self.model_id or GENERAL_MODEL

        system_prompt = self._build_system_prompt()
        tools_schema = self._openai_tools()

        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        # Seed multi-turn history so the model sees real user/assistant
        # alternation. If pipeline passed a compaction summary, fold it in
        # as a system note before the prior turns.
        if self._history_summary:
            messages.append({
                "role": "system",
                "content": f"Summary of earlier turns: {self._history_summary}",
            })
        for turn in self._history_turns:
            role = turn.get("role")
            content = (turn.get("content") or "").strip()
            if not content or role not in ("user", "assistant"):
                continue
            messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": task})

        api_key = _resolve_key("OPENAI_API_KEY")
        loop = asyncio.get_event_loop()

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

            # ── Streaming request ───────────────────────────────────────────
            # Use stream=True so the webview can render text token-by-token
            # via the `stream` WS event type. Tool-call fragments arrive
            # interleaved with text deltas; we buffer them and only invoke
            # tools after the stream closes.
            #
            # gpt-5 / gpt-5-mini / gpt-5-nano / gpt-5.5 reject any non-default
            # temperature ("Unsupported value: 'temperature' does not support
            # 0.7 with this model"). Pass it conditionally.
            from utils.llm_utils import supports_custom_temperature
            include_temp = supports_custom_temperature(model_id)

            # Snapshot Portkey trace headers HERE, in the async coroutine,
            # before submitting _open_stream to run_in_executor. Python's
            # loop.run_in_executor does NOT propagate ContextVars to the
            # worker thread — if we called portkey_extra_headers() inside
            # _open_stream we'd read defaults (empty trace_id) and Portkey
            # would mint a fresh UUID per call instead of grouping under our
            # chat session_id.
            from core.portkey import portkey_extra_headers as _pk_headers_fn
            _pk_headers = _pk_headers_fn()

            def _open_stream(msgs=messages, tc=tool_choice, pk_headers=_pk_headers):
                import time
                client = _openai_client(api_key)
                last_err = None
                for attempt in range(5):
                    try:
                        kwargs: dict = dict(
                            model=model_id, messages=msgs,
                            tools=tools_schema, tool_choice=tc,
                            stream=True,
                            stream_options={"include_usage": True},
                        )
                        if include_temp:
                            kwargs["temperature"] = 0.7
                        if pk_headers:
                            kwargs["extra_headers"] = pk_headers
                        return client.chat.completions.create(**kwargs)
                    except Exception as e:
                        last_err = e
                        if attempt < 4:
                            time.sleep(2 ** attempt)
                raise last_err

            llm_started = time.monotonic()
            stream = await loop.run_in_executor(None, _open_stream)

            # Drain the stream on the worker loop. We send each content
            # delta to the webview with send_stream so the user sees tokens
            # materialize live. We intentionally do NOT send a final
            # send_thought with the full text — the webview's finalizeStream
            # (fired by the next `action` / `thought` / `done` event) already
            # commits the streamed content to history as an 'agent' entry.
            accumulated_content = ""
            accumulated_tool_calls: dict[int, dict] = {}   # index → {id, name, arguments}
            finish_reason: str | None = None
            usage_data = None

            def _drain_chunk(chunk):
                """Extract fields from one stream chunk (runs in executor)."""
                return chunk

            # The OpenAI SDK's stream iterator is sync; iterate it on the
            # executor to avoid blocking the event loop.
            def _next_chunk(it):
                try:
                    return next(it), False
                except StopIteration:
                    return None, True

            stream_iter = iter(stream)
            while True:
                # Mid-stream cancellation. Without this Stop only takes
                # effect at iteration boundaries, which can be 30+ seconds
                # away on a long answer. Closing the iterator drops the
                # underlying HTTP connection.
                if self.session.store.is_cancelled():
                    log.info("agent.stream_cancelled", agent=self.name, provider="openai")
                    try:
                        stream.close()
                    except Exception:
                        pass
                    return AgentResult(output="Pipeline stopped by user.", error="")
                chunk, done = await loop.run_in_executor(None, _next_chunk, stream_iter)
                if done:
                    break
                if chunk is None:
                    continue

                # Some final chunks (the usage-only terminator) carry no choices.
                if chunk.usage:
                    usage_data = chunk.usage
                if not chunk.choices:
                    continue
                ch = chunk.choices[0]
                delta = ch.delta
                if getattr(ch, "finish_reason", None):
                    finish_reason = ch.finish_reason

                # Text delta — stream straight to the user
                if delta and delta.content:
                    accumulated_content += delta.content
                    try:
                        await self.session.send_stream(self.name, delta.content)
                    except Exception:
                        pass

                # Tool-call deltas are delivered piecewise. Buffer per index.
                if delta and delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        slot = accumulated_tool_calls.setdefault(idx, {
                            "id": None, "name": None, "arguments": "",
                        })
                        if tc_delta.id:
                            slot["id"] = tc_delta.id
                        fn = getattr(tc_delta, "function", None)
                        if fn:
                            if fn.name:
                                slot["name"] = fn.name
                            if fn.arguments:
                                slot["arguments"] += fn.arguments

            llm_ms = int((time.monotonic() - llm_started) * 1000)

            # Log token usage (include_usage gives us a final usage chunk)
            if usage_data:
                from utils.llm_utils import log_token_usage
                from services.llm import record_llm_usage
                in_t = getattr(usage_data, "prompt_tokens", 0) or 0
                out_t = getattr(usage_data, "completion_tokens", 0) or 0
                tot_t = getattr(usage_data, "total_tokens", None)
                await log_token_usage(
                    user_id=self.session.user.get("user_id", ""),
                    session_id=self.session.session_id,
                    agent=self.name,
                    model=model_id,
                    input_tokens=in_t,
                    output_tokens=out_t,
                )
                # Per-session JSONL trail for cost analysis. No-op when
                # _usage_ctx isn't set (e.g. unit tests, scripts that
                # invoke the agent loop outside the pipeline_job entrypoint).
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

    async def _run_anthropic(self, task: str) -> AgentResult:
        import asyncio
        import anthropic
        from utils.llm_utils import _resolve_key
        # Per-agent override wins, otherwise default Sonnet 4.6.
        model_id = self.model_id or CODING_MODEL

        system_prompt = self._build_system_prompt()
        tools_schema = self._anthropic_tools()

        # Seed messages with prior turns for true multi-turn alternation.
        # Anthropic requires alternating user/assistant; the pipeline's
        # _build_history_context already preserves that order. If we have
        # a compaction summary, prepend it as a synthetic user note so the
        # earliest preserved role is still `user`.
        messages: list[dict] = []
        if self._history_summary:
            messages.append({
                "role": "user",
                "content": [{
                    "type": "text",
                    "text": f"[summary of earlier turns]: {self._history_summary}",
                }],
            })
            messages.append({
                "role": "assistant",
                "content": [{"type": "text", "text": "Understood — continuing from there."}],
            })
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

        api_key = _resolve_key("ANTHROPIC_API_KEY")
        client = anthropic.AsyncAnthropic(api_key=api_key)

        for i in range(self.max_iterations):
            # Check cancellation before each LLM call
            if self.session.store.is_cancelled():
                log.info("agent.cancelled", agent=self.name)
                return AgentResult(output="Pipeline stopped by user.", error="")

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

            # ── Streaming request ───────────────────────────────────────────
            # Anthropic's SDK exposes `messages.stream()`. We iterate text
            # deltas live to send_stream, and buffer tool_use input deltas
            # for the post-stream tool execution branch.
            last_err = None
            llm_started = time.monotonic()

            assistant_content: list[dict] = []
            tool_uses: list = []
            stop_reason: str | None = None
            input_tokens = 0
            output_tokens = 0

            for attempt in range(5):
                try:
                    assistant_content = []
                    tool_uses = []
                    stop_reason = None

                    async with client.messages.stream(
                        model=model_id,
                        max_tokens=16384,
                        system=system_prompt,
                        messages=messages,
                        tools=tools_schema,
                        tool_choice=tool_choice,
                        temperature=0.7,
                    ) as stream:
                        async for event in stream:
                            # Mid-stream cancellation — exit the async-for
                            # so the context manager closes the connection.
                            if self.session.store.is_cancelled():
                                log.info("agent.stream_cancelled", agent=self.name, provider="anthropic")
                                return AgentResult(output="Pipeline stopped by user.", error="")
                            # content_block_delta events carry text / input_json fragments
                            if event.type == "content_block_delta":
                                delta = event.delta
                                if getattr(delta, "type", "") == "text_delta" and delta.text:
                                    try:
                                        await self.session.send_stream(self.name, delta.text)
                                    except Exception:
                                        pass

                        final_msg = await stream.get_final_message()
                        stop_reason = final_msg.stop_reason
                        if final_msg.usage:
                            input_tokens = final_msg.usage.input_tokens or 0
                            output_tokens = final_msg.usage.output_tokens or 0
                        # Rebuild the same assistant_content + tool_uses
                        # structure the old non-streaming path produced.
                        for block in final_msg.content:
                            if block.type == "text" and block.text:
                                assistant_content.append({"type": "text", "text": block.text})
                            elif block.type == "tool_use":
                                assistant_content.append({
                                    "type": "tool_use",
                                    "id": block.id,
                                    "name": block.name,
                                    "input": block.input,
                                })
                                tool_uses.append(block)
                    break
                except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
                    last_err = e
                    if attempt < 4:
                        await asyncio.sleep(2 ** attempt)
            else:
                if last_err:
                    raise last_err

            llm_ms = int((time.monotonic() - llm_started) * 1000)

            # Log token usage
            if input_tokens or output_tokens:
                from utils.llm_utils import log_token_usage
                from services.llm import record_llm_usage
                await log_token_usage(
                    user_id=self.session.user.get("user_id", ""),
                    session_id=self.session.session_id,
                    agent=self.name,
                    model=model_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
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

        try:
            if self.llm_provider == "anthropic":
                result = await self._run_anthropic(task)
            else:
                result = await self._run_openai(task)
        except Exception as e:
            log.exception("agent.exception", agent=self.name)
            raise
        finally:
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
