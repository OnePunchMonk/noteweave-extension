"""
agents/hypothesis.py — Hypothesis ReACT agent.

Uses the full search pipeline: search → rerank → select → download → E3 deep analysis → recommendation.
"""
from __future__ import annotations

import json
import logging

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import HYPOTHESIS_STATIC
from services.tools.analysis import e3_critic_tool
from services.tools.search import search_papers_tool

logger = logging.getLogger(__name__)


class HypothesisAgent(ReACTAgent):
    name = "hypothesis"
    max_iterations = 6
    static_prompt = HYPOTHESIS_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(e3_critic_tool())
        self.register_tool(search_papers_tool())

    async def _save_stage_context(self, result: dict) -> None:
        from datetime import datetime
        papers = self.session.state.get("papers", [])
        session_id = self.session.state.get("query_session_id", "")

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Hypothesis Results\n",
            f"**Session ID:** {session_id}",
            f"**Papers found:** {len(papers)}\n",
        ]

        if papers:
            lines.append("## Selected Papers")
            for i, p in enumerate(papers, 1):
                score = f" (relevance: {p.get('rerank_score', '?')})" if p.get('rerank_score') else ""
                lines.append(f"{i}. **{p.get('title', 'Untitled')}** ({p.get('year', '?')}){score}")
                abstract = p.get('abstract', '')
                if abstract:
                    lines.append(f"   {abstract[:200]}...")
                lines.append("")

        instructions = self.session.state.get("instructions_md", "")
        if instructions:
            lines.append("\n## Experimental Plan (from recommender)\n")
            lines.append(instructions[:5000])
            if len(instructions) > 5000:
                lines.append(f"\n... (truncated, {len(instructions)} chars total)")

        content = "\n".join(lines)
        try:
            await self.session.send_action(self.name, "write_file", {"path": ".noteweave/context_hypothesis.md", "content": content})
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def _load_brief_from_context(self) -> dict:
        try:
            await self.session.send_action(self.name, "read_file", {"path": ".noteweave/context_planner.md", "offset": 0, "limit": 8000})
            content = await self.session.wait_observation("read_file", timeout=10)
            if content:
                import re
                match = re.search(r'```json\s*(\{.*?\})\s*```', content, re.DOTALL)
                if match:
                    return json.loads(match.group(1))
        except Exception as e:
            logger.warning("Could not load brief from context: %s", e)
        return {}

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        brief = self.session.state.get("brief", {})
        if not brief.get("system_description"):
            brief = await self._load_brief_from_context()
            if brief.get("system_description"):
                self.session.state["brief"] = brief

        if brief.get("system_description"):
            task = f"{task}\n\nResearchBrief (from planner):\n```json\n{json.dumps(brief, indent=2, default=str)}\n```"
            task += "\n\nThe brief is ready. Call run_full_pipeline immediately."
        else:
            task += "\n\nNo ResearchBrief found. Ask the user to run the planner first."

        result = await super().run(task, context)
        return AgentResult(output={
            "papers": self.session.state.get("papers", []),
            "paper_records": self.session.state.get("paper_records", []),
            "query_session_id": self.session.state.get("query_session_id", ""),
        })
