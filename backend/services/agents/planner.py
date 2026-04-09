"""
agents/planner.py — Planner ReACT agent.

Gathers info from user, searches for datasets via Tavily, and builds
a resxiv ResearchBrief (10-point struct).
"""
from __future__ import annotations

import json
import logging
from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import PLANNER_STATIC
from services.tools.common import ask_user_tool
from services.tools.datasets import search_datasets_tool
from services.tools.brief import finalize_brief_tool

logger = logging.getLogger(__name__)


class PlannerAgent(ReACTAgent):
    name = "planner"
    max_iterations = 15
    static_prompt = PLANNER_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(search_datasets_tool(self.name))
        self.register_tool(finalize_brief_tool())

    async def _save_stage_context(self, result: dict) -> None:
        """Save a clean, readable ResearchBrief — not raw JSON dump."""
        brief = self.session.state.get("brief", {})
        if not brief:
            return await super()._save_stage_context(result)

        from datetime import datetime
        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Research Plan\n",
            f"**Topic:** {brief.get('system_description', '')}",
            f"**Domain:** {brief.get('domain', 'General')}",
            f"**Dataset:** {brief.get('dataset', 'TBD')} [{brief.get('dataset_source', '')}:{brief.get('dataset_id', '')}]" if brief.get('dataset_id') else f"**Dataset:** {brief.get('dataset', 'TBD')}",
            f"**Metric:** {brief.get('primary_metric', 'TBD')} (current: {brief.get('current_value', 0)}, target: {brief.get('target_value', 0)})",
            f"**Hardware:** {brief.get('hardware', '1x GPU')}",
            f"**Timeline:** {brief.get('timeline_days', 14)} days",
            f"**Prior work:** {brief.get('tried_so_far', 'none')}",
            f"**Prior results:** {brief.get('prior_results', 'none')}",
            f"**Failure condition:** {brief.get('failure_condition', 'No improvement')}",
            "",
            "## ResearchBrief (JSON)",
            "```json",
            json.dumps(brief, indent=2, default=str),
            "```",
        ]
        content = "\n".join(lines)

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_planner.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        return AgentResult(output={"brief": self.session.state.get("brief", {}),
                                    "requirements": self.session.state.get("requirements", "")})
