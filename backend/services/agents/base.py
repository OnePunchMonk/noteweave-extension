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
from services.tools.filesystem import file_tools, write_file_tool, bash_tool, finish_tool
from utils.llm_utils import GENERAL_MODEL, CODING_MODEL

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
        return build_system_prompt(
            static_prefix=self.static_prompt,
            tools_block="",
            workspace_summary=workspace_summary,
        )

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

            def _call(msgs=messages):
                import time
                client = _openai_client(api_key)
                last_err = None
                for attempt in range(5):
                    try:
                        return client.chat.completions.create(
                            model=GENERAL_MODEL, messages=msgs,
                            tools=tools_schema, tool_choice="auto", temperature=0.7,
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

            for tc in message.tool_calls:
                tool_name = tc.function.name
                try:
                    tool_args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_args = {}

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
        """Return a copy of a tool_results user-message with observations truncated."""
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
                        tool_choice={"type": "auto"},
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

            # Process tool calls
            tool_results = []
            for block in tool_uses:
                tool_name = block.name
                tool_args = block.input or {}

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
