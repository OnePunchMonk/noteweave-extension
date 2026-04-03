"""
agents/draft.py — Draft ReACT agent.

Writes a research paper section by section using LLM.
Uses resxiv's recommendation plan as the outline and BFTS results as data.
"""
from __future__ import annotations

import json

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import DRAFT_STATIC


SECTIONS = ["Abstract", "Introduction", "Related Work", "Method", "Experiments", "Conclusion"]


class DraftAgent(ReACTAgent):
    name = "draft"
    max_iterations = 15
    static_prompt = DRAFT_STATIC
    enable_bash = False
    enable_read_file = True   # Read results, plots, plan
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="write_section",
            description="Write one section of the paper. Content should be LaTeX.",
            parameters={
                "section_name": {"type": "string", "enum": SECTIONS},
                "content": {"type": "string", "description": "LaTeX content"},
            },
            execute=self._write_section,
        ))

        # write_file, read_file, bash are inherited from base class

    async def _write_section(self, session, section_name: str = "", content: str = "") -> str:
        await session.send({
            "type": "draft_section",
            "section_key": section_name.lower().replace(" ", "_"),
            "section_title": section_name,
            "content": content,
        })
        # Accumulate draft
        draft = session.state.get("draft", "")
        draft += f"\n\n\\section{{{section_name}}}\n{content}"
        session.state["draft"] = draft
        return f"Section '{section_name}' written ({len(content)} chars)."

    async def _noop(self, session, **kwargs) -> str:
        return ""

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        return AgentResult(output={"draft": self.session.state.get("draft", "")})
