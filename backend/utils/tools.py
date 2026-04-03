"""
utils/tools.py — Tool definitions and executor for all NoteWeave agents.

Tools follow the OpenAI function-calling schema so any agent can call
llm_with_tools() and get read / write / bash capabilities automatically.

Protocol (backend → frontend → backend):
  read_file  →  {type:"request_file", path}  →  file_queue  (file_content msg)
  write_file →  {type:"write_file", path, content}  (fire-and-forget)
  bash       →  {type:"run_code", command, cwd, iteration:0}  →  exec_queue
  grep       →  same as bash with a grep command
"""
from __future__ import annotations

import json

# ── Tool schemas (OpenAI format) ───────────────────────────────────────────────

AGENT_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read a file from the user's workspace. Use relative paths. "
                "Returns the file content as text."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the file within the workspace",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Write or overwrite a file in the user's workspace. "
                "Creates parent directories as needed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to write",
                    },
                    "content": {
                        "type": "string",
                        "description": "Full file content to write",
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": (
                "Run a shell command in the workspace directory. "
                "Returns stdout, stderr and exit code. "
                "Use for: listing files, running scripts, installing packages, etc."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute",
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": (
                "Search for a pattern in files under the workspace. "
                "Returns matching lines with file names and line numbers."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Regex or literal pattern to search for",
                    },
                    "path": {
                        "type": "string",
                        "description": "File or directory to search in (default: . = whole workspace)",
                    },
                    "recursive": {
                        "type": "boolean",
                        "description": "Search recursively through directories (default true)",
                    },
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        },
    },
]


# ── Tool executor ──────────────────────────────────────────────────────────────

class ToolExecutor:
    """
    Dispatches tool calls to the frontend FileSystemBridge over WebSocket
    and awaits results via the session queues on ConnectionState.

    Modes (conn.agent_mode):
      "auto" — execute immediately, no approval needed
      "ask"  — send tool_approval_request to UI, wait for user approval/deny
      "plan" — describe the tool call but do not execute it
    """

    def __init__(self, conn, agent: str) -> None:
        self.conn = conn      # core.session.ConnectionState
        self.agent = agent

    async def execute(self, name: str, arguments: str) -> str:
        """Parse and execute a single tool call. Returns result as string."""
        try:
            args: dict = json.loads(arguments) if arguments else {}
        except json.JSONDecodeError:
            return f"[error] malformed tool arguments JSON: {arguments!r}"

        mode = getattr(self.conn, "agent_mode", "auto")

        # Plan mode: describe but don't run
        if mode == "plan":
            return f"[plan mode] would call {name}({arguments}) — not executed"

        # Ask mode: request user approval before executing
        if mode == "ask":
            call_id = f"{name}_{id(arguments)}"
            await self.conn.send({
                "type": "tool_approval_request",
                "tool": name,
                "args": arguments,
                "id": call_id,
            })
            # Wait for user decision (30s timeout)
            import asyncio
            try:
                decision = await asyncio.wait_for(
                    self.conn.tool_approval_queue.get(), timeout=30.0
                )
            except asyncio.TimeoutError:
                return "[denied] approval timed out"
            if not decision.get("approved", False):
                return f"[denied] user denied {name}"

        # Log every tool call to backend stdout
        arg_preview = arguments[:120].replace("\n", " ") if arguments else ""
        print(f"[TOOL] [{self.agent}] {name}({arg_preview}{'…' if len(arguments or '') > 120 else ''})")

        if name == "read_file":
            result = await self._read_file(args.get("path", ""))
        elif name == "write_file":
            result = await self._write_file(args.get("path", ""), args.get("content", ""))
        elif name == "bash":
            result = await self._bash(args.get("command", ""))
        elif name == "grep":
            pattern = args.get("pattern", "")
            path = args.get("path", ".")
            recursive = args.get("recursive", True)
            flag = "-rn" if recursive else "-n"
            cmd = f"grep {flag} {json.dumps(pattern)} {json.dumps(path)} 2>&1 | head -200"
            result = await self._bash(cmd)
        else:
            result = f"[error] unknown tool: {name}"

        result_preview = str(result)[:120].replace("\n", " ")
        print(f"[TOOL] [{self.agent}] {name} → {result_preview}{'…' if len(str(result)) > 120 else ''}")
        return result

    async def _read_file(self, path: str) -> str:
        await self.conn.send({"type": "request_file", "path": path})
        result = await self.conn.file_queue.get()
        content = result.get("content", "")
        if not content:
            return f"[error] could not read file: {path}"
        return content

    async def _write_file(self, path: str, content: str) -> str:
        await self.conn.send({"type": "write_file", "path": path, "content": content})
        return f"[ok] wrote {path}"

    async def _bash(self, command: str) -> str:
        cwd = self.conn.workspace_path or "."
        await self.conn.send({
            "type": "run_code",
            "command": command,
            "cwd": cwd,
            "iteration": 0,
        })
        result = await self.conn.exec_queue.get()
        stdout = (result.get("stdout") or "").strip()
        stderr = (result.get("stderr") or "").strip()
        exit_code = result.get("exit_code", 0)

        parts: list[str] = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append(f"[stderr]\n{stderr}")
        parts.append(f"[exit {exit_code}]")
        return "\n".join(parts)
