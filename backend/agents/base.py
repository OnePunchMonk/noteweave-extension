"""
agents/base.py — ReACT agent base class with caching-friendly prompts
and persistent workspace context.

Prompt structure:
  STATIC PREFIX (cached by LLM provider):
    - Agent identity + rules
    - Tool descriptions + response format
  DYNAMIC SUFFIX (changes per call):
    - Prior stage contexts (.noteweave/context_*.md)
    - Workspace scan summary
    - User message + conversation history
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from prompts.base import build_system_prompt
from utils.llm_utils import llm_response, GENERAL_MODEL

logger = logging.getLogger(__name__)


@dataclass
class Tool:
    """A tool available to a ReACT agent."""
    name: str
    description: str
    parameters: dict
    execute: Callable[..., Awaitable[str]]
    runs_on_client: bool = False


@dataclass
class AgentResult:
    """What an agent returns to the orchestrator."""
    output: dict = field(default_factory=dict)
    error: str = ""


# ── Response format (static, cached) ─────────────────────────────────────────

RESPONSE_FORMAT = """## Response Format
Always respond in this EXACT format:

Thought: <your reasoning about what to do next>
Action: <tool_name>
Action Input: <json args>

OR when you are done:

Thought: <your final reasoning>
Final Answer: <json result>

IMPORTANT:
- Always start with Thought:
- Action Input must be valid JSON on a single line
- Final Answer must be valid JSON on a single line
- Never skip the Thought: line
"""


class ReACTAgent:
    """
    Base ReACT agent with:
    - Caching-friendly prompt structure (static prefix + dynamic suffix)
    - Persistent workspace context (.noteweave/context_*.md)
    - Common tools: bash, write_file, read_file (available to ALL agents)
    """

    name: str = "agent"
    static_prompt: str = ""  # Override in subclass — the CACHED part
    max_iterations: int = 10

    # Override in subclass to control which tools are available
    enable_bash: bool = False
    enable_read_file: bool = True
    enable_write_file: bool = False

    def __init__(self, session) -> None:
        self.session = session
        self._tools: dict[str, Tool] = {}

        # Register tools based on agent capabilities
        if self.enable_read_file:
            self.register_tool(Tool(
                name="list_files",
                description="List files in a directory on the user's machine. Returns file names, one per line.",
                parameters={"path": {"type": "string", "description": "Directory path (relative to workspace, e.g. '.' or '.noteweave')"}},
                execute=self._noop_client,
                runs_on_client=True,
            ))
            self.register_tool(Tool(
                name="read_file",
                description="Read a file (or a chunk of it) from the user's machine.",
                parameters={
                    "path": {"type": "string", "description": "File path (relative to workspace)"},
                    "offset": {"type": "integer", "description": "Start reading from this byte offset (default 0)"},
                    "limit": {"type": "integer", "description": "Max bytes to read (default 4000)"},
                },
                execute=self._noop_client,
                runs_on_client=True,
            ))
            self.register_tool(Tool(
                name="grep_file",
                description="Search for a pattern in a file. Returns matching lines with line numbers. Use this to find specific info in large files.",
                parameters={
                    "path": {"type": "string", "description": "File path (relative to workspace)"},
                    "pattern": {"type": "string", "description": "Search pattern (case-insensitive substring match)"},
                },
                execute=self._noop_client,
                runs_on_client=True,
            ))

        if self.enable_write_file:
            self.register_tool(Tool(
                name="write_file",
                description="Write content to a file on the user's machine.",
                parameters={
                    "path": {"type": "string", "description": "File path (relative to workspace)"},
                    "content": {"type": "string", "description": "File content"},
                },
                execute=self._noop_client,
                runs_on_client=True,
            ))

        if self.enable_bash:
            self.register_tool(Tool(
                name="bash",
                description="Run a shell command on the user's machine. Use for: creating dirs, installing packages, git, listing files, etc.",
                parameters={"command": {"type": "string", "description": "Shell command to execute"}},
                execute=self._noop_client,
                runs_on_client=True,
            ))

    async def _noop_client(self, session, **kwargs) -> str:
        return ""

    def register_tool(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    # ── Prompt building (caching-friendly) ────────────────────────────────────

    def _tools_block(self) -> str:
        """Build tools description — part of STATIC cached prefix."""
        lines = ["# Available Tools\n"]
        for t in self._tools.values():
            params_str = json.dumps(t.parameters, indent=2)
            lines.append(f"### {t.name}\n{t.description}\nParameters: {params_str}\n")
        lines.append(RESPONSE_FORMAT)
        return "\n".join(lines)

    def _build_system_prompt(self) -> str:
        """Build full system prompt: static prefix (cached) + dynamic suffix."""
        # Static parts (CACHED by LLM provider)
        static_prefix = self.static_prompt
        tools_block = self._tools_block()

        # Dynamic parts (change per call — from client-provided workspace scan)
        workspace_summary = self.session.workspace_summary or f"Workspace: {self.session.workspace_path or 'unknown'}"

        return build_system_prompt(
            static_prefix=static_prefix,
            tools_block=tools_block,
            workspace_summary=workspace_summary,
        )

    # ── ReACT loop ────────────────────────────────────────────────────────────

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        """Run the ReACT loop with workspace-aware prompts."""
        await self.session.send_agent_switch(self.name, f"Starting {self.name}...")

        system_prompt = self._build_system_prompt()
        messages: list[dict] = [{"role": "user", "content": task}]

        for i in range(self.max_iterations):
            response, _ = await llm_response(
                prompt=messages[-1]["content"] if messages[-1]["role"] == "user" else "",
                system=system_prompt,
                history=messages[:-1] if messages[-1]["role"] == "user" else messages,
            )

            await self.session.send_thought(self.name, response)
            messages.append({"role": "assistant", "content": response})

            if "Final Answer:" in response:
                # Prevent premature Final Answer on first iteration (no tools used yet)
                if i == 0 and self.name != "orchestrator":
                    messages.append({"role": "user", "content": "You must use at least one tool before giving a Final Answer. Use an Action to proceed with the task."})
                    continue

                answer_text = response.split("Final Answer:", 1)[1].strip()
                try:
                    result = json.loads(answer_text)
                except (json.JSONDecodeError, ValueError):
                    result = {"text": answer_text}

                # Persist context for this stage (writes to client workspace)
                await self._save_stage_context(result)
                return AgentResult(output=result)

            if "Action:" in response:
                action_name, action_input = self._parse_action(response)

                if action_name not in self._tools:
                    observation = f"Error: Unknown tool '{action_name}'. Available: {list(self._tools.keys())}"
                else:
                    tool = self._tools[action_name]
                    logger.info(f"[{self.name}] Tool: {action_name} | Args: {json.dumps(action_input, default=str)[:200]}")
                    print(f"[{self.name}] ⚙ {action_name}({json.dumps(action_input, default=str)[:200]})", flush=True)
                    try:
                        if tool.runs_on_client:
                            observation = await self._client_tool_call(tool, action_input)
                        else:
                            await self.session.send_action(self.name, action_name, action_input)
                            observation = await tool.execute(self.session, **action_input)
                    except Exception as e:
                        logger.exception(f"Tool {action_name} failed")
                        observation = f"Error: {type(e).__name__}: {e}"

                    obs_preview = observation[:200] if observation else "(empty)"
                    print(f"[{self.name}] → {obs_preview}", flush=True)

                # Truncate long observations to avoid blowing context window
                MAX_OBS_CHARS = 8000
                if len(observation) > MAX_OBS_CHARS:
                    observation = observation[:MAX_OBS_CHARS] + f"\n\n... (truncated, {len(observation)} chars total. Use read_file with offset/limit to see specific parts.)"
                messages.append({"role": "user", "content": f"Observation: {observation}"})
            else:
                messages.append({"role": "user", "content": "Continue. Use an Action or provide a Final Answer."})

        return AgentResult(error=f"Agent {self.name} hit max iterations ({self.max_iterations})")

    async def _save_stage_context(self, result: dict) -> None:
        """Save this agent's output to workspace context on the CLIENT side."""
        # Build a readable summary
        if isinstance(result, dict):
            summary = json.dumps(result, indent=2, default=str)[:3000]
        else:
            summary = str(result)[:3000]

        from datetime import datetime
        content = f"<!-- Updated: {datetime.now().isoformat()} -->\n## {self.name.title()} Output\n\n```json\n{summary}\n```"

        # Write to client's workspace via write_file action
        try:
            await self.session.send_action(self.name, "write_file", {
                "path": f".noteweave/context_{self.name}.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass  # non-critical — don't fail the agent if context save fails

    async def _client_tool_call(self, tool: Tool, args: dict) -> str:
        await self.session.send_action(self.name, tool.name, args)
        return await self.session.wait_observation(tool.name)

    def _parse_action(self, response: str) -> tuple[str, dict]:
        action_name = ""
        action_input = {}

        for line in response.split("\n"):
            line = line.strip()
            if line.startswith("Action:"):
                action_name = line.split("Action:", 1)[1].strip()
            elif line.startswith("Action Input:"):
                raw = line.split("Action Input:", 1)[1].strip()
                rest = response.split("Action Input:", 1)[1].strip()
                try:
                    action_input = json.loads(rest)
                except (json.JSONDecodeError, ValueError):
                    try:
                        action_input = json.loads(raw)
                    except (json.JSONDecodeError, ValueError):
                        action_input = {"raw": raw}

        return action_name, action_input
