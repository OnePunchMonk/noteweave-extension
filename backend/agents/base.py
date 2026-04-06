"""
agents/base.py — ReACT agent base class using native tool calling.

Supports both OpenAI and Anthropic providers via the `llm_provider` class attribute.
Tools are called via the API's function calling mechanism — no text parsing needed.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from prompts.base import build_system_prompt
from utils.llm_utils import GENERAL_MODEL, CODING_MODEL

logger = logging.getLogger(__name__)


@dataclass
class Tool:
    """A tool available to a ReACT agent."""
    name: str
    description: str
    parameters: dict  # OpenAI JSON Schema format
    execute: Callable[..., Awaitable[str]]
    runs_on_client: bool = False
    timeout: float = 0  # 0 = no timeout


@dataclass
class AgentResult:
    """What an agent returns to the orchestrator."""
    output: dict = field(default_factory=dict)
    error: str = ""


# ── Common tool definitions (reused across agents) ──────────────────────────

def _file_tools() -> list[Tool]:
    """Read-only file tools."""
    async def _noop(session, **kw): return ""
    return [
        Tool(
            name="list_files",
            description="List files in a directory on the user's machine.",
            parameters={"type": "object", "properties": {"path": {"type": "string", "description": "Directory path"}}, "required": ["path"]},
            execute=_noop, runs_on_client=True,
        ),
        Tool(
            name="read_file",
            description="Read a file (or a chunk of it) from the user's machine.",
            parameters={"type": "object", "properties": {
                "path": {"type": "string", "description": "File path"},
                "offset": {"type": "integer", "description": "Byte offset (default 0)"},
                "limit": {"type": "integer", "description": "Max bytes (default 4000)"},
            }, "required": ["path"]},
            execute=_noop, runs_on_client=True,
        ),
        Tool(
            name="grep_file",
            description="Search for a pattern in a file. Returns matching lines with line numbers.",
            parameters={"type": "object", "properties": {
                "path": {"type": "string", "description": "File path"},
                "pattern": {"type": "string", "description": "Search pattern"},
            }, "required": ["path", "pattern"]},
            execute=_noop, runs_on_client=True,
        ),
    ]


def _write_tool() -> Tool:
    async def _noop(session, **kw): return ""
    return Tool(
        name="write_file",
        description="Write content to a file on the user's machine. Creates parent dirs automatically.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string", "description": "File path"},
            "content": {"type": "string", "description": "File content"},
        }, "required": ["path", "content"]},
        execute=_noop, runs_on_client=True,
    )


def _bash_tool() -> Tool:
    async def _noop(session, **kw): return ""
    return Tool(
        name="bash",
        description="Run a shell command on the user's machine.",
        parameters={"type": "object", "properties": {
            "command": {"type": "string", "description": "Shell command"},
        }, "required": ["command"]},
        execute=_noop, runs_on_client=True,
    )


def _finish_tool() -> Tool:
    async def _noop(session, **kw): return ""
    return Tool(
        name="finish",
        description="Call this when you are done with the task. Provide a JSON summary of results.",
        parameters={"type": "object", "properties": {
            "result": {"type": "object", "description": "Summary of what was accomplished"},
        }, "required": ["result"]},
        execute=_noop, runs_on_client=False,
    )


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
            for t in _file_tools():
                self.register_tool(t)
        if self.enable_write_file:
            self.register_tool(_write_tool())
        if self.enable_bash:
            self.register_tool(_bash_tool())
        self.register_tool(_finish_tool())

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
        if tool_name not in self._tools:
            return f"Error: Unknown tool '{tool_name}'. Available: {list(self._tools.keys())}"

        tool = self._tools[tool_name]
        logger.info(f"[{self.name}] Tool: {tool_name} | Args: {json.dumps(tool_args, default=str)[:200]}")
        print(f"[{self.name}] ⚙ {tool_name}({json.dumps(tool_args, default=str)[:200]})", flush=True)

        try:
            if tool.runs_on_client:
                observation = await self._client_tool_call(tool, tool_args)
            else:
                await self.session.send_action(self.name, tool_name, tool_args)
                observation = await tool.execute(self.session, **tool_args)
        except Exception as e:
            logger.exception(f"Tool {tool_name} failed")
            observation = f"Error: {type(e).__name__}: {e}"

        obs_preview = observation[:200] if observation else "(empty)"
        print(f"[{self.name}] → {obs_preview}", flush=True)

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

            response = await loop.run_in_executor(None, _call)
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
            last_err = None
            response = None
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

        if self.llm_provider == "anthropic":
            return await self._run_anthropic(task)
        else:
            return await self._run_openai(task)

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
