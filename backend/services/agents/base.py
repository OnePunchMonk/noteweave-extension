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
from services.tools.common import plan_tool, plan_update_tool
from services.tools.filesystem import file_tools, write_file_tool, bash_tool, finish_tool
from utils.llm_utils import GENERAL_MODEL, CODING_MODEL


# Tools that should never trigger a permission prompt in ask mode. These are
# internal agent bookkeeping, user-interaction primitives, or zero-risk state
# updates — prompting for them would just generate noise.
#
# Anything NOT in this set is considered a real-work tool (external API calls,
# file writes, shell, downloads, analysis, search) and will be gated.
_UNGATED_TOOLS = {
    # User-interaction / control flow
    "ask_user", "chat", "finish",
    # Plan scaffolding (the plan itself is a user-visible block, not an action)
    "plan", "plan_update",
    # Orchestrator-internal routing — handing a task off to another agent is
    # not a side-effecting action from the user's perspective.
    "route_to_agent", "run_continuation",
    # Brief finalization just persists a structured dict — no IO.
    "finalize_brief",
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
    max_iterations: int = 10
    llm_provider: str = "openai"  # "openai" or "anthropic"

    enable_bash: bool = False
    enable_read_file: bool = True
    enable_write_file: bool = False

    def __init__(self, session) -> None:
        self.session = session
        self._tools: dict[str, Tool] = {}

        if self.enable_read_file:
            for t in file_tools():
                self.register_tool(t)
        if self.enable_write_file:
            self.register_tool(write_file_tool())
        if self.enable_bash:
            self.register_tool(bash_tool())
        self.register_tool(finish_tool())
        # plan + plan_update are always available. plan is required on turn 1
        # in plan mode; plan_update lets the agent tick off items as it runs
        # so the UI can render live progress.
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
            runtime_block_parts.append(
                "- In plan mode, you MUST call `plan(...)` first to record a checklist, steps, rationale, "
                "and the tools you intend to use. After that, execute the plan. Off-plan tool calls will "
                "receive a nudge to re-plan."
            )
        # Regardless of mode, if a plan with a checklist exists, instruct the
        # agent to keep plan_update in sync so the UI can render live progress.
        if plan_text and "Checklist:" in plan_text:
            runtime_block_parts.append(
                "- Keep the checklist live: before starting an item, call `plan_update(index, status='in_progress')`; "
                "when finished, call `plan_update(index, status='done')`. The UI renders this as a live TODO list."
            )
        if plan_text:
            runtime_block_parts.append(f"\n### Current plan\n{plan_text}")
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
        detail = ""
        if isinstance(tool_args, dict):
            for hint in ("query", "path", "command", "pattern", "title", "url"):
                v = tool_args.get(hint)
                if isinstance(v, str) and v:
                    detail = f" — {hint}: {v[:80]}"
                    break
        return f"Agent wants to {verb}{detail}."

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

        MAX_OBS_CHARS = 8000
        if len(observation) > MAX_OBS_CHARS:
            observation = observation[:MAX_OBS_CHARS] + f"\n\n... (truncated, {len(observation)} chars total)"

        nudge = await self._check_plan_consistency(tool_name)
        if nudge:
            observation = (observation or "") + nudge

        return observation

    # ── OpenAI loop ──────────────────────────────────────────────────────────

    async def _run_openai(self, task: str) -> AgentResult:
        import asyncio
        from utils.llm_utils import _openai_client, _resolve_key

        system_prompt = self._build_system_prompt()
        tools_schema = self._openai_tools()

        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": task})

        api_key = _resolve_key("OPENAI_API_KEY")
        loop = asyncio.get_event_loop()

        for i in range(self.max_iterations):
            # Check cancellation before each LLM call
            if self.session.store.is_cancelled():
                log.info("agent.cancelled", agent=self.name)
                return AgentResult(output="Pipeline stopped by user.", error="")

            # Plan-mode: force the first turn to call `plan` until a plan exists.
            try:
                force_plan = (
                    self.session.get_mode() == "plan"
                    and not self.session.store.get_plan()
                )
            except Exception:
                force_plan = False
            tool_choice = (
                {"type": "function", "function": {"name": "plan"}}
                if force_plan
                else "auto"
            )

            def _call(msgs=messages, tc=tool_choice):
                import time
                client = _openai_client(api_key)
                last_err = None
                for attempt in range(5):
                    try:
                        return client.chat.completions.create(
                            model=GENERAL_MODEL, messages=msgs,
                            tools=tools_schema, tool_choice=tc, temperature=0.7,
                        )
                    except Exception as e:
                        last_err = e
                        if attempt < 4:
                            time.sleep(2 ** attempt)
                raise last_err

            llm_started = time.monotonic()
            response = await loop.run_in_executor(None, _call)
            llm_ms = int((time.monotonic() - llm_started) * 1000)

            # Log token usage
            if response.usage:
                from utils.llm_utils import log_token_usage
                await log_token_usage(
                    user_id=self.session.user.get("user_id", ""),
                    session_id=self.session.session_id,
                    agent=self.name,
                    model=GENERAL_MODEL,
                    input_tokens=response.usage.prompt_tokens or 0,
                    output_tokens=response.usage.completion_tokens or 0,
                )
                log.info(
                    "llm.call",
                    agent=self.name,
                    provider="openai",
                    model=GENERAL_MODEL,
                    input_tokens=response.usage.prompt_tokens or 0,
                    output_tokens=response.usage.completion_tokens or 0,
                    duration_ms=llm_ms,
                    iteration=i,
                )
            else:
                log.info("llm.call", agent=self.name, provider="openai", model=GENERAL_MODEL, duration_ms=llm_ms, iteration=i)

            choice = response.choices[0]
            message = choice.message

            if message.content:
                await self.session.send_thought(self.name, message.content)

            assistant_msg: dict = {"role": "assistant", "content": message.content or ""}
            if message.tool_calls:
                assistant_msg["tool_calls"] = [
                    {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in message.tool_calls
                ]
            messages.append(assistant_msg)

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

            # If the LLM batched ask_user with action tools in one response,
            # run only ask_user and reject the siblings. Otherwise the sibling
            # tools (e.g. search_papers) would execute with arguments the LLM
            # generated *before* the user answered — classic race.
            has_ask_user = any(c.function.name == "ask_user" for c in message.tool_calls)
            siblings_rejected = has_ask_user and len(message.tool_calls) > 1

            for tc in message.tool_calls:
                tool_name = tc.function.name
                try:
                    tool_args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_args = {}

                if siblings_rejected and tool_name != "ask_user":
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": (
                            "Skipped: you called ask_user in the same turn. "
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

        return AgentResult(error=f"Agent {self.name} hit max iterations ({self.max_iterations})")

    def _validate_finish(self) -> str | None:
        """Override in subclass to reject premature finish. Return error string to reject, None to accept."""
        return None

    # ── Anthropic loop ───────────────────────────────────────────────────────

    async def _run_anthropic(self, task: str) -> AgentResult:
        import asyncio
        import anthropic
        from utils.llm_utils import _resolve_key

        system_prompt = self._build_system_prompt()
        tools_schema = self._anthropic_tools()

        messages: list[dict] = [{"role": "user", "content": task}]

        api_key = _resolve_key("ANTHROPIC_API_KEY")
        client = anthropic.AsyncAnthropic(api_key=api_key)

        for i in range(self.max_iterations):
            # Check cancellation before each LLM call
            if self.session.store.is_cancelled():
                log.info("agent.cancelled", agent=self.name)
                return AgentResult(output="Pipeline stopped by user.", error="")

            # Plan-mode: force the first turn to call `plan` until a plan exists.
            try:
                force_plan = (
                    self.session.get_mode() == "plan"
                    and not self.session.store.get_plan()
                )
            except Exception:
                force_plan = False
            tool_choice = (
                {"type": "tool", "name": "plan"}
                if force_plan
                else {"type": "auto"}
            )

            last_err = None
            response = None
            llm_started = time.monotonic()
            for attempt in range(5):
                try:
                    response = await client.messages.create(
                        model=CODING_MODEL,
                        max_tokens=16384,
                        system=system_prompt,
                        messages=messages,
                        tools=tools_schema,
                        tool_choice=tool_choice,
                        temperature=0.7,
                    )
                    break
                except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
                    last_err = e
                    if attempt < 4:
                        await asyncio.sleep(2 ** attempt)
            if response is None:
                raise last_err
            llm_ms = int((time.monotonic() - llm_started) * 1000)

            # Log token usage
            if response.usage:
                from utils.llm_utils import log_token_usage
                await log_token_usage(
                    user_id=self.session.user.get("user_id", ""),
                    session_id=self.session.session_id,
                    agent=self.name,
                    model=CODING_MODEL,
                    input_tokens=response.usage.input_tokens or 0,
                    output_tokens=response.usage.output_tokens or 0,
                )
                log.info(
                    "llm.call",
                    agent=self.name,
                    provider="anthropic",
                    model=CODING_MODEL,
                    input_tokens=response.usage.input_tokens or 0,
                    output_tokens=response.usage.output_tokens or 0,
                    duration_ms=llm_ms,
                    iteration=i,
                )
            else:
                log.info("llm.call", agent=self.name, provider="anthropic", model=CODING_MODEL, duration_ms=llm_ms, iteration=i)

            # Process response content blocks
            assistant_content = []
            tool_uses = []

            for block in response.content:
                if block.type == "text" and block.text:
                    await self.session.send_thought(self.name, block.text)
                    assistant_content.append({"type": "text", "text": block.text})
                elif block.type == "tool_use":
                    assistant_content.append({
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input,
                    })
                    tool_uses.append(block)

            messages.append({"role": "assistant", "content": assistant_content})

            # No tool calls — model is done
            if not tool_uses:
                if response.stop_reason == "end_turn":
                    rejection = self._validate_finish()
                    if rejection:
                        messages.append({"role": "user", "content": [{"type": "text", "text": rejection}]})
                        continue
                    text = "".join(b.text for b in response.content if hasattr(b, "text") and b.text)
                    result = {"text": text}
                    await self._save_stage_context(result)
                    return AgentResult(output=result)
                continue

            # Reject siblings when ask_user is batched with action tools — see
            # the equivalent block in _run_openai for rationale.
            has_ask_user = any(b.name == "ask_user" for b in tool_uses)
            siblings_rejected = has_ask_user and len(tool_uses) > 1

            # Process tool calls
            tool_results = []
            for block in tool_uses:
                tool_name = block.name
                tool_args = block.input or {}

                if siblings_rejected and tool_name != "ask_user":
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": (
                            "Skipped: you called ask_user in the same turn. "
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

            messages.append({"role": "user", "content": tool_results})

        return AgentResult(error=f"Agent {self.name} hit max iterations ({self.max_iterations})")

    # ── Main entry point ─────────────────────────────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        await self.session.send_agent_switch(self.name, f"Starting {self.name}...")
        log.info("agent.start", agent=self.name, provider=self.llm_provider, task_chars=len(task or ""))
        started = time.monotonic()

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
