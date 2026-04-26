"""
services/tools/memory.py — Per-session memory tools.

Each chat session keeps a single `.noteweave/memory.md` (workspace-level —
the user only ever has one chat at a time per workspace). Agents append
durable observations there: user preferences expressed mid-chat, key
decisions, working hypotheses, paths the user has already pointed at, etc.

Two tools:
  - read_memory  — return the full memory.md content (or empty string).
  - write_memory — append (default) or replace memory.md.

Both go through the existing client-side write_file/read_file bridge, so
the file lives in the user's workspace and survives backend restarts.
"""
from __future__ import annotations

from datetime import datetime

from services.agents.types import Tool


_MEMORY_PATH = ".noteweave/memory.md"


def read_memory_tool(agent_name: str) -> Tool:
    """Read the per-session memory file from the user's workspace."""

    async def _read_memory(session, max_chars: int = 8000) -> str:
        try:
            await session.send_action(
                agent_name, "read_file",
                {"path": _MEMORY_PATH, "offset": 0, "limit": int(max_chars)},
            )
            content = await session.wait_observation("read_file", timeout=10)
        except Exception as e:
            return f"(memory read failed: {e})"
        if not content or content.startswith("(file empty"):
            return "(memory empty — call write_memory to seed it)"
        return content

    return Tool(
        name="read_memory",
        description=(
            "Read the persistent memory for this chat session "
            "(.noteweave/memory.md). Use at the start of a turn to recall "
            "user preferences, prior decisions, and durable context "
            "established earlier. Returns the full file or '(memory empty)'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "max_chars": {
                    "type": "integer",
                    "description": "Truncation cap (default 8000).",
                },
            },
            "required": [],
        },
        execute=_read_memory,
    )


def write_memory_tool(agent_name: str) -> Tool:
    """Append (or replace) the per-session memory file."""

    async def _write_memory(
        session, content: str = "", mode: str = "append",
    ) -> str:
        if not content or not content.strip():
            return "Error: content is required."

        mode = (mode or "append").lower()
        if mode not in ("append", "replace"):
            return f"Error: mode must be 'append' or 'replace', got {mode!r}."

        ts = datetime.now().isoformat(timespec="seconds")

        if mode == "replace":
            # Overwrite — caller has assembled the full doc.
            new_content = content.rstrip() + "\n"
        else:
            # Append. Read existing then concat. (Two round-trips, but
            # avoids needing a server-side append action.)
            existing = ""
            try:
                await session.send_action(
                    agent_name, "read_file",
                    {"path": _MEMORY_PATH, "offset": 0, "limit": 32000},
                )
                got = await session.wait_observation("read_file", timeout=10)
                if got and not got.startswith("(file empty"):
                    existing = got.rstrip() + "\n\n"
                else:
                    existing = "# Session Memory\n\n"
            except Exception:
                existing = "# Session Memory\n\n"

            new_content = (
                f"{existing}<!-- {ts} -->\n"
                f"{content.strip()}\n"
            )

        try:
            await session.send_action(agent_name, "write_file", {
                "path": _MEMORY_PATH,
                "content": new_content,
            })
            await session.wait_observation("write_file", timeout=10)
        except Exception as e:
            return f"Error writing memory: {e}"

        action = "Replaced" if mode == "replace" else "Appended to"
        return f"{action} {_MEMORY_PATH} ({len(new_content)} chars total)."

    return Tool(
        name="write_memory",
        description=(
            "Persist a durable note to the per-session memory file "
            "(.noteweave/memory.md). Use sparingly — only for facts that "
            "matter across turns: user preferences ('prefers OA papers'), "
            "key decisions ('targeting NeurIPS 2025'), working hypotheses, "
            "or paths the user has anchored on. Default mode is 'append'; "
            "use 'replace' only when consolidating after compaction."
        ),
        parameters={
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Markdown content to write. Keep it 1-5 lines per call.",
                },
                "mode": {
                    "type": "string",
                    "description": "'append' (default) or 'replace'.",
                },
            },
            "required": ["content"],
        },
        execute=_write_memory,
    )
