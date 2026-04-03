"""
agents/planner.py — Planner ReACT agent.

Gathers info from user and builds a resxiv ResearchBrief (10-point struct).
"""
from __future__ import annotations

import json
from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import PLANNER_STATIC


class PlannerAgent(ReACTAgent):
    name = "planner"
    max_iterations = 15
    static_prompt = PLANNER_STATIC
    enable_bash = False
    enable_read_file = True   # Can read workspace files for context
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question to gather info for the research brief.",
            parameters={"question": {"type": "string"}},
            execute=self._ask_user,
        ))

        self.register_tool(Tool(
            name="finalize_brief",
            description="Finalize the ResearchBrief when all info is gathered.",
            parameters={
                "system_description": {"type": "string"},
                "primary_metric": {"type": "string"},
                "current_value": {"type": "number"},
                "target_value": {"type": "number"},
                "dataset": {"type": "string"},
                "tried_so_far": {"type": "string"},
                "prior_results": {"type": "string"},
                "hardware": {"type": "string"},
                "timeline_days": {"type": "integer"},
                "failure_condition": {"type": "string"},
                "current_method": {"type": "string"},
                "current_library": {"type": "string"},
                "domain": {"type": "string"},
            },
            execute=self._finalize_brief,
        ))

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _finalize_brief(self, session, **kwargs) -> str:
        from resxiv.search.models import ResearchBrief

        brief = ResearchBrief(
            system_description=kwargs.get("system_description", ""),
            primary_metric=kwargs.get("primary_metric", "performance"),
            current_value=float(kwargs.get("current_value", 0.0)),
            target_value=float(kwargs.get("target_value", 0.0)),
            dataset=kwargs.get("dataset", ""),
            tried_so_far=kwargs.get("tried_so_far", ""),
            prior_results=kwargs.get("prior_results", ""),
            hardware=kwargs.get("hardware", "1x GPU"),
            timeline_days=int(kwargs.get("timeline_days", 14)),
            failure_condition=kwargs.get("failure_condition", "No improvement over baseline"),
            current_method=kwargs.get("current_method", ""),
            current_library=kwargs.get("current_library", ""),
            domain=kwargs.get("domain", ""),
        )

        # Store in session state
        session.state["brief"] = brief.__dict__ if hasattr(brief, '__dict__') else kwargs
        session.state["requirements"] = json.dumps(session.state["brief"], indent=2, default=str)

        return "ResearchBrief finalized."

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
            f"**Dataset:** {brief.get('dataset', 'TBD')}",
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
