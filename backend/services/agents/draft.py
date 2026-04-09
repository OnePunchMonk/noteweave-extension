"""
agents/draft.py — Draft ReACT agent with sectional writeup.

Adapts the ai-scientist-v2 sectional writing pipeline:
1. Gather context (results, code, papers, figures)
2. Ask user for conference target
3. Download/setup conference LaTeX template
4. Plan sections (LLM decides which sections, dependencies, budget)
5. Write each section individually with dependency context
6. Assemble into final .tex, compile to PDF
7. Fix compilation errors in a loop
"""
from __future__ import annotations

import json
import os
import re

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import DRAFT_STATIC
from services.tools.common import ask_user_tool
from services.tools.web import web_search_tool
from services.tools.draft_tools import write_section_tool, assemble_and_compile_tool


class DraftAgent(ReACTAgent):
    name = "draft"
    max_iterations = 50
    static_prompt = DRAFT_STATIC
    llm_provider = "openai"
    enable_bash = True
    enable_read_file = True
    enable_write_file = True

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(web_search_tool())
        self.register_tool(write_section_tool())
        self.register_tool(assemble_and_compile_tool())

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        papers = self.session.state.get("papers", [])
        brief = self.session.state.get("brief", {})

        if papers:
            paper_summary = "\n".join(f"- {p['title']}" for p in papers[:5])
            task = f"{task}\n\nSelected papers:\n{paper_summary}"
        if brief:
            task = f"{task}\n\nResearch brief:\n{json.dumps(brief, indent=2, default=str)[:2000]}"

        # Load prior draft context
        prior_context = await self._load_draft_context()
        if prior_context:
            task += f"\n\n## Prior Draft Context (DO NOT re-ask these questions)\n{prior_context}"

        result = await super().run(task, context)

        return AgentResult(output={
            "draft": self.session.state.get("draft_path", ""),
            "pdf": self.session.state.get("pdf_path", ""),
            "sections_written": list(self.session.state.get("section_store", {}).keys()),
        })

    async def _execute_tool(self, tool_name: str, tool_args: dict) -> str:
        """Block writing main.tex directly — must use write_section + assemble_and_compile."""
        if tool_name == "write_file":
            path = tool_args.get("path", "")
            if "main.tex" in path:
                return (
                    "BLOCKED: Do NOT write main.tex directly. "
                    "Use write_section() for each section, then assemble_and_compile() to build main.tex. "
                    "Start with: write_section('abstract', 'Abstract', '<latex body>')"
                )
        return await super()._execute_tool(tool_name, tool_args)

    def _validate_finish(self) -> str | None:
        """Reject finish if no sections were written or PDF wasn't compiled."""
        store = self.session.state.get("section_store", {})
        required = {"abstract", "introduction", "method", "experiments", "conclusion"}
        written = set(store.keys())
        missing = required - written

        if not store:
            return (
                "REJECTED: You haven't written ANY sections yet. "
                "You MUST use write_section to write each section before finishing. "
                "Start with: write_section('abstract', 'Abstract', '<latex body>')"
            )
        if missing:
            return (
                f"REJECTED: Missing required sections: {', '.join(sorted(missing))}. "
                f"Written so far: {', '.join(sorted(written))}. "
                f"Write the missing sections with write_section, then call assemble_and_compile."
            )
        if not self.session.state.get("pdf_path"):
            return (
                "REJECTED: PDF has not been compiled yet. "
                "Call assemble_and_compile() to build main.tex and compile to PDF."
            )
        return None

    async def _save_stage_context(self, result: dict) -> None:
        """Save meaningful draft context — sections written, PDF path, conference."""
        store = self.session.state.get("section_store", {})
        sections_summary = {k: f"{v.get('chars', 0)} chars" for k, v in store.items() if isinstance(v, dict)}

        context = {
            "conference": self.session.state.get("conference", ""),
            "sections_written": sections_summary,
            "pdf_path": self.session.state.get("pdf_path", ""),
            "draft_path": self.session.state.get("draft_path", ""),
        }

        from datetime import datetime
        content = (
            f"<!-- Updated: {datetime.now().isoformat()} -->\n"
            f"## Draft Context\n\n```json\n{json.dumps(context, indent=2)}\n```"
        )

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_draft.md",
                "content": content,
            })
            await self.session.wait_observation("write_file")
        except Exception:
            pass

    async def _load_draft_context(self) -> str:
        try:
            await self.session.send_action(self.name, "read_file", {"path": ".noteweave/context_draft.md"})
            content = await self.session.wait_observation("read_file", timeout=10)
            if content and content not in ("(empty)", "(file empty or not found)", ""):
                return content
        except Exception:
            pass
        return ""
