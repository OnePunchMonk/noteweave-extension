"""Client-side tool executor — mirrors extension FileSystemBridge.ts.

The backend WS pipeline sends `action` frames; we run the tool locally and
send back an `observation` over the same WS. Tools supported (parity with
extension): write_file, write_file_binary, read_file, run_code/bash,
list_files, grep_file.

BFTS tools (run_bfts / bfts_stop / bfts_query) are explicitly NOT supported
here — we return an observation telling the server to skip, so the agent
gracefully degrades.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from pathlib import Path
from typing import Any


class ToolExecutor:
    def __init__(self, workspace: str):
        self.workspace = Path(workspace).resolve()

    # ── path resolution ──
    def _resolve(self, rel: str) -> Path:
        p = Path(rel)
        if p.is_absolute():
            return p
        return self.workspace / p

    # ── write_file ──
    async def write_file(self, path: str, content: str) -> dict:
        full = self._resolve(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content or "", "utf-8")
        return {"success": True}

    async def write_file_binary(self, path: str, b64_content: str) -> dict:
        full = self._resolve(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = base64.b64decode(b64_content or "")
        except (ValueError, TypeError) as e:
            return {"success": False, "error": f"bad base64: {e}"}
        full.write_bytes(data)
        return {"success": True}

    # ── read_file ──
    async def read_file(self, path: str, offset: int = 0, limit: int | None = None) -> str:
        full = self._resolve(path)
        try:
            content = full.read_text("utf-8")
        except FileNotFoundError:
            return f"(file not found: {path})"
        except (OSError, UnicodeDecodeError) as e:
            return f"(read_file error: {e})"
        size = len(content)
        if size == 0:
            return f"(file is empty: {path})"
        start = max(0, offset or 0)
        if start >= size:
            return f"(offset {start} is past end of file; file size = {size} bytes)"
        end = start + limit if limit else None
        return content[start:end]

    # ── bash / run_code ──
    async def run_command(self, command: str, cwd: str | None = None) -> dict:
        cwd_path = Path(cwd).resolve() if cwd else self.workspace
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd_path),
                env=os.environ.copy(),
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return {"stdout": "", "stderr": "(command timed out after 120s)", "exit_code": 124}
            return {
                "stdout": stdout.decode("utf-8", errors="replace"),
                "stderr": stderr.decode("utf-8", errors="replace"),
                "exit_code": proc.returncode or 0,
            }
        except OSError as e:
            return {"stdout": "", "stderr": f"(spawn error: {e})", "exit_code": 1}

    # ── list_files ──
    async def list_files(self, path: str = ".") -> str:
        full = self._resolve(path)
        if not full.exists():
            return f"Error: path does not exist: {path}"
        if not full.is_dir():
            return f"Error: not a directory: {path}"
        try:
            entries = sorted(full.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as e:
            return f"Error: {e}"
        if not entries:
            return "(empty directory)"
        lines = []
        for e in entries:
            name = e.name + ("/" if e.is_dir() else "")
            lines.append(name)
        return "\n".join(lines)

    # ── grep_file ──
    _REGEX_META = re.compile(r"[\\|()\[\]?+*^$.]")

    async def grep_file(self, path: str, pattern: str) -> str:
        full = self._resolve(path)
        if not full.exists():
            return f"(file not found: {path})"
        try:
            text = full.read_text("utf-8", errors="replace")
        except OSError as e:
            return f"(grep_file error: {e})"
        if self._REGEX_META.search(pattern or ""):
            try:
                rx = re.compile(pattern)
                matcher = lambda line: bool(rx.search(line))
            except re.error as e:
                return f"(grep_file: bad pattern: {e})"
        else:
            needle = (pattern or "").lower()
            matcher = lambda line: needle in line.lower()
        matches: list[str] = []
        for i, line in enumerate(text.splitlines(), 1):
            if matcher(line):
                matches.append(f"{i}: {line}")
            if len(matches) >= 200:
                matches.append("(truncated at 200 matches)")
                break
        if not matches:
            return f"(no matches for '{pattern}')"
        return "\n".join(matches)

    # ── dispatcher ──
    async def execute(self, tool: str, args: dict) -> tuple[str, str]:
        """Returns (observation_string, ui_preview_string). The observation
        is JSON-encoded for structured tools (write_file, run_code) and
        plain text for read_file/list_files/grep_file — matching the
        extension's wire format (AgentClient.ts:686-803)."""
        args = args or {}
        if tool == "write_file":
            res = await self.write_file(args.get("path", ""), args.get("content", ""))
            return json.dumps(res), f"✓ wrote {args.get('path', '?')}"
        if tool == "write_file_binary":
            res = await self.write_file_binary(args.get("path", ""), args.get("content", ""))
            return json.dumps(res), f"✓ wrote {args.get('path', '?')} (binary)"
        if tool == "read_file":
            content = await self.read_file(
                args.get("path", ""),
                int(args.get("offset") or 0),
                int(args["limit"]) if args.get("limit") else None,
            )
            return content, content[:500]
        if tool in ("run_code", "bash"):
            res = await self.run_command(args.get("command", ""), args.get("cwd"))
            preview = (res.get("stdout") or res.get("stderr") or "(no output)")[:500]
            return json.dumps(res), preview
        if tool == "list_files":
            res = await self.list_files(args.get("path", "."))
            return res, res[:500]
        if tool == "grep_file":
            res = await self.grep_file(args.get("path", ""), args.get("pattern", ""))
            return res, res[:500]
        # BFTS family — explicitly unsupported in CLI
        if tool in ("run_bfts", "bfts_stop", "bfts_query"):
            err = json.dumps({
                "error": "bfts is not supported in the noteweave CLI",
                "hint": "use the VS Code extension for best-first tree search experiments",
            })
            return err, "✗ bfts not supported in CLI"
        # Unknown tool — let the server know we can't handle it
        return json.dumps({"error": f"unknown tool: {tool}"}), f"✗ unknown tool: {tool}"
