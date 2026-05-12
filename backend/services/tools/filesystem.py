"""
services/tools/filesystem.py — File system tools: list, read, grep, write, bash.

Client-side tools (runs_on_client=True) are dispatched to the extension/CLI
via WebSocket. The execute function is a no-op — the agent base class handles
the WebSocket round-trip in _client_tool_call().
"""
from __future__ import annotations

from services.agents.types import Tool


async def _noop(session, **kw):
    return ""


def list_files_tool() -> Tool:
    return Tool(
        name="list_files",
        description=(
            "List files in a directory on the user's machine. "
            "Only files that were previously written by write_file or write_file_binary exist here. "
            "Do NOT assume a file exists unless a prior write_file/write_file_binary observation "
            "confirmed it was written to that exact path."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path"},
            },
            "required": ["path"],
        },
        execute=_noop,
        runs_on_client=True,
    )


def read_file_tool() -> Tool:
    return Tool(
        name="read_file",
        description=(
            "Read a file (or a chunk of it) from the user's machine. Use this for any "
            "local file path the user references in their message (e.g. files in their "
            "workspace, source code under their project root, markdown docs they cite) "
            "as well as files that a prior write_file/write_file_binary observation "
            "confirmed were written. This is the right tool for `file://` paths and any "
            "absolute or workspace-relative path — do NOT try `read_url` for local files. "
            "Caveat for agent-written artifacts only: download_and_read writes ONLY "
            "metadata.json and paper.pdf to .noteweave/papers/<slug>/. There is no "
            "text.txt on the client — use the text returned directly from "
            "download_and_read instead of trying to re-read it from disk."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "offset": {"type": "integer", "description": "Byte offset (default 0)"},
                "limit": {"type": "integer", "description": "Max bytes (default 4000)"},
            },
            "required": ["path"],
        },
        execute=_noop,
        runs_on_client=True,
        # read_file's own `limit` arg defaults to 4000; allow headroom for
        # the path/offset header line the client adds.
        obs_chars=5000,
    )


def grep_file_tool() -> Tool:
    return Tool(
        name="grep_file",
        description=(
            "Search for a pattern in a file on the user's machine. Returns matching lines with line numbers. "
            "IMPORTANT: only call this for paths confirmed by a prior write_file observation. "
            "download_and_read writes only metadata.json and paper.pdf to .noteweave/papers/<slug>/ — "
            "there is NO text.txt on the client. Paper text lives in session memory; use it directly. "
            "Calling grep_file on a path that was never written will always return '(file not found)'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "pattern": {"type": "string", "description": "Search pattern"},
            },
            "required": ["path", "pattern"],
        },
        execute=_noop,
        runs_on_client=True,
    )


def write_file_tool() -> Tool:
    return Tool(
        name="write_file",
        description=(
            "Write content to a file on the user's machine. Creates parent dirs automatically. "
            "After a successful write, the path is valid for subsequent read_file/grep_file calls."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "content": {"type": "string", "description": "File content"},
            },
            "required": ["path", "content"],
        },
        execute=_noop,
        runs_on_client=True,
    )


def bash_tool() -> Tool:
    return Tool(
        name="bash",
        description="Run a shell command on the user's machine.",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command"},
            },
            "required": ["command"],
        },
        execute=_noop,
        runs_on_client=True,
        # Keep bash output bounded — long log dumps belong on disk; the LLM
        # only needs the tail to decide what to do next.
        obs_chars=4000,
    )


def finish_tool() -> Tool:
    return Tool(
        name="finish",
        description="Call this when you are done with the task. Provide a JSON summary of results.",
        parameters={
            "type": "object",
            "properties": {
                "result": {"type": "object", "description": "Summary of what was accomplished"},
            },
            "required": ["result"],
        },
        execute=_noop,
        runs_on_client=False,
    )


def file_tools() -> list[Tool]:
    """Read-only file tools (list, read, grep)."""
    return [list_files_tool(), read_file_tool(), grep_file_tool()]
