"""
agents/reviewer.py — Reviewer ReACT agent.

Uses resxiv's E3 enhanced two-pass critic to review the draft paper.
The same system used to analyze downloaded papers — now applied to our own draft.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import REVIEWER_STATIC
from services.tools.analysis import review_with_e3_tool
from services.tools.common import ask_user_tool

logger = logging.getLogger(__name__)


class ReviewerAgent(ReACTAgent):
    name = "reviewer"
    max_iterations = 8
    static_prompt = REVIEWER_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(review_with_e3_tool())
        self.register_tool(ask_user_tool(self.name))

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # Inject draft into task
        draft = self.session.state.get("draft", "")
        if draft:
            task = f"{task}\n\nDraft to review:\n{draft[:3000]}..."

        result = await super().run(task, context)

        # Check if user approved or wants to cycle
        decision = "approve"  # default
        if result.output:
            text = str(result.output)
            if "cycle" in text.lower() or "revise" in text.lower():
                decision = "cycle"

        return AgentResult(output={
            "review": self.session.state.get("review", ""),
            "decision": decision,
            "cycle_count": self.session.state.get("cycle_count", 0) + (1 if decision == "cycle" else 0),
        })


    # Helper functions moved to agents/tools_e3.py
