"""
utils/tools.py — Tool definitions and executor for all NoteWeave agents.

Tools follow the OpenAI function-calling schema so any agent can call
llm_with_tools() and get read / write / bash / search capabilities.

Protocol (backend → frontend → backend):
  read_file       →  {type:"request_file", path}           →  file_queue
  write_file      →  {type:"write_file", path, content}    (fire-and-forget)
  bash            →  {type:"run_code", command, cwd}        →  exec_queue
  grep            →  bash with grep command
  search_datasets →  Tavily HuggingFace/Kaggle search       (server-side)
  run_extractor   →  S2 PDF download + deep analysis        (server-side, long)
"""
from __future__ import annotations

import asyncio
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
                    "path": {"type": "string", "description": "Relative path to the file"},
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
            "description": "Write or overwrite a file in the user's workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path":    {"type": "string", "description": "Relative path to write"},
                    "content": {"type": "string", "description": "Full file content"},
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
                "Returns stdout, stderr and exit code."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to execute"},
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
            "description": "Search for a pattern in workspace files. Returns matching lines.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern":   {"type": "string", "description": "Regex or literal pattern"},
                    "path":      {"type": "string", "description": "File or directory (default: .)"},
                    "recursive": {"type": "boolean", "description": "Recursive search (default true)"},
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": (
                "List files and directories in the workspace. "
                "Call this first when you're not sure what files exist before trying to read one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory to list (default: . = workspace root)",
                    },
                    "recursive": {
                        "type": "boolean",
                        "description": "List recursively (default false)",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_datasets",
            "description": (
                "Search HuggingFace and Kaggle for machine-learning datasets relevant to a topic. "
                "Returns a list of dataset IDs, sources, and descriptions. "
                "Use this when you need to find a dataset for an experiment."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural-language description of the dataset you need",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_extractor",
            "description": (
                "Download full PDFs for a list of Semantic Scholar papers and run deep analysis. "
                "Use this when instructions.md requests deep PDF analysis or when a thorough "
                "literature review is needed. Returns combined analysis text from all papers."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "paper_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of Semantic Scholar paper IDs or PDF URLs to download",
                    },
                    "topic": {
                        "type": "string",
                        "description": "Research topic for context",
                    },
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
        },
    },
]

# ── Per-agent tool subsets ─────────────────────────────────────────────────────
# Only expose the tools each agent actually needs to prevent hallucinated calls.

def tools_for(agent: str) -> list[dict]:
    """Return the appropriate tool subset for the given agent name."""
    _by_name = {t["function"]["name"]: t for t in AGENT_TOOLS}

    subsets: dict[str, list[str]] = {
        # Orchestrator: list + read workspace files for context
        "orchestrator": ["list_files", "read_file"],
        # Planner: list + read files — never writes or runs code
        "planner":      ["list_files", "read_file"],
        # Hypothesis: list + read files + run extractor for deep PDF analysis
        "hypothesis":   ["list_files", "read_file", "run_extractor"],
        # Coding: full workspace access + dataset search
        "coding":       ["list_files", "read_file", "write_file", "bash", "grep", "search_datasets"],
        # Draft: list + read files (results, plots, code) to write the paper
        "draft":        ["list_files", "read_file", "grep"],
        # Reviewer: list + read files to review
        "reviewer":     ["list_files", "read_file", "grep"],
    }

    names = subsets.get(agent, ["read_file"])
    return [_by_name[n] for n in names if n in _by_name]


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
            return f"[plan mode] would call {name}({arguments}) - not executed"

        # Ask mode: request user approval before executing
        if mode == "ask":
            call_id = f"{name}_{id(arguments)}"
            await self.conn.send({
                "type": "tool_approval_request",
                "tool": name,
                "args": arguments,
                "id": call_id,
            })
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
        print(f"[TOOL] [{self.agent}] {name}({arg_preview}{'...' if len(arguments or '') > 120 else ''})")

        if name == "read_file":
            result = await self._read_file(args.get("path", ""))
        elif name == "list_files":
            result = await self._list_files(args.get("path", "."), args.get("recursive", False))
        elif name == "write_file":
            result = await self._write_file(args.get("path", ""), args.get("content", ""))
        elif name == "bash":
            result = await self._bash(args.get("command", ""))
        elif name == "grep":
            pattern   = args.get("pattern", "")
            path      = args.get("path", ".")
            recursive = args.get("recursive", True)
            flag = "-rn" if recursive else "-n"
            cmd  = f"grep {flag} {json.dumps(pattern)} {json.dumps(path)} 2>&1 | head -200"
            result = await self._bash(cmd)
        elif name == "search_datasets":
            result = await self._search_datasets(args.get("query", ""))
        elif name == "run_extractor":
            result = await self._run_extractor(
                args.get("paper_ids", []),
                args.get("topic", ""),
            )
        else:
            result = f"[error] unknown tool: {name}"

        result_preview = str(result)[:120].replace("\n", " ")
        print(f"[TOOL] [{self.agent}] {name} -> {result_preview}{'...' if len(str(result)) > 120 else ''}")
        return result

    # ── Workspace tools (round-trip via WebSocket) ────────────────────────────

    async def _list_files(self, path: str, recursive: bool) -> str:
        flag = "-R" if recursive else ""
        cmd  = f"find {json.dumps(path)} -maxdepth {'10' if recursive else '2'} -not -path '*/.*' | sort | head -100"
        return await self._bash(cmd)

    async def _read_file(self, path: str) -> str:
        await self.conn.send({"type": "request_file", "path": path})
        result = await self.conn.file_queue.get()
        content = result.get("content", "")
        return content if content else f"[error] could not read file: {path}"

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
        result    = await self.conn.exec_queue.get()
        stdout    = (result.get("stdout") or "").strip()
        stderr    = (result.get("stderr") or "").strip()
        exit_code = result.get("exit_code", 0)
        parts: list[str] = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append(f"[stderr]\n{stderr}")
        parts.append(f"[exit {exit_code}]")
        return "\n".join(parts)

    # ── Server-side tools (no WebSocket round-trip needed) ────────────────────

    async def _search_datasets(self, query: str) -> str:
        """Search HuggingFace + Kaggle via Tavily. Returns formatted list."""
        import functools
        from utils.dataset_utils import _search_datasets as _tavily_search

        loop = asyncio.get_event_loop()
        results = await _tavily_search(query)

        if not results:
            return "No datasets found for that query. Try a broader search term."

        lines = [f"Found {len(results)} datasets:"]
        for i, d in enumerate(results[:8], 1):
            lines.append(
                f"{i}. [{d['source']}] {d['id']}"
                + (f" - {d.get('title','')[:60]}" if d.get('title') else "")
            )
        return "\n".join(lines)

    async def _run_extractor(self, paper_ids: list, topic: str) -> str:
        """Download PDFs from Semantic Scholar and run deep paper analysis."""
        import functools
        import os
        import tempfile

        from utils.llm_utils import _resolve_key
        from research.tools.semantic_scholar import SemanticScholarSearchTool
        from research.perform_ideation_temp_free import _run_extractor_on_pdfs

        s2_key = _resolve_key("s2_api_key", "S2_API_KEY") or None
        s2     = SemanticScholarSearchTool(api_key=s2_key)

        # Build paper dicts from IDs/URLs if needed
        papers: list[dict] = []
        for pid in (paper_ids or []):
            if pid.startswith("http"):
                papers.append({"externalIds": {}, "openAccessPdf": {"url": pid}, "title": pid})
            else:
                papers.append({"paperId": pid, "title": pid})

        if not papers:
            return "[extractor] No paper IDs provided — pass paper IDs or PDF URLs."

        await self.conn.stream_text(self.agent, f"\n[extractor] Downloading {len(papers)} PDFs...\n")

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_dir    = os.path.join(tmp_dir, "pdfs")
            output_dir = os.path.join(tmp_dir, "analysis")
            os.makedirs(pdf_dir, exist_ok=True)
            os.makedirs(output_dir, exist_ok=True)

            loop = asyncio.get_event_loop()
            downloaded = await loop.run_in_executor(
                None,
                functools.partial(s2.download_pdfs, papers, pdf_dir),
            )

            if not downloaded:
                return "[extractor] No PDFs could be downloaded (papers may not have open-access PDFs)."

            await self.conn.stream_text(
                self.agent,
                f"[extractor] Downloaded {len(downloaded)} PDFs. Running deep analysis...\n",
            )

            analysis = await loop.run_in_executor(
                None,
                functools.partial(_run_extractor_on_pdfs, downloaded, output_dir),
            )

        if not analysis:
            return "[extractor] Analysis complete but no content extracted."

        # Trim to avoid overwhelming context
        return analysis[:8000]
