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

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import REVIEWER_STATIC

logger = logging.getLogger(__name__)


class ReviewerAgent(ReACTAgent):
    name = "reviewer"
    max_iterations = 8
    static_prompt = REVIEWER_STATIC
    enable_bash = False
    enable_read_file = True   # Read draft from workspace
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="review_with_e3",
            description=(
                "Run resxiv's E3 enhanced two-pass critic on the paper draft. "
                "Returns a structured 13-section review with scores and recommendations."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "draft": {"type": "string", "description": "The paper draft to review (LaTeX or plain text)"},
                    "domain": {"type": "string", "description": "Research domain (auto, nlp, cv, rl, etc.)"},
                },
                "required": ["draft", "domain"],
            },
            execute=self._review_with_e3,
        ))

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user whether to approve the paper or cycle for revision.",
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question to ask the user"},
                },
                "required": ["question"],
            },
            execute=self._ask_user,
        ))

    async def _review_with_e3(self, session, draft: str = "", domain: str = "auto") -> str:
        """Run E3 two-pass critic on the draft using shared tool."""
        if not draft:
            draft = session.state.get("draft", "")
        if not draft:
            return "No draft available to review."

        from agents.tools_e3 import run_e3_critic
        review_text = await run_e3_critic(session, text=draft, domain=domain, title="Paper Draft")
        session.state["review"] = review_text
        return review_text

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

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
