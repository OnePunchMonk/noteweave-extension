"""
agents/scoping.py — Scoping ReACT agent.

Turns a vague user query into a concrete research brief via a handful of
clarifying questions (and optionally reading docs the user referenced),
then emits a structured brief that exploration consumes verbatim.

Tools:
  - ask_user        (shared)
  - read_doc        (shared / pulls workspace context)
  - plan / plan_update (for multi-step question flows, inherited via enable_plan)
  - finalize_scope  (emits the brief and terminates scoping)
  - finish          (inherited; called after finalize_scope)
"""
from __future__ import annotations

import json
import logging

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import SCOPING_STATIC
from services.tools.common import ask_user_tool
from services.tools.scoping_tools import finalize_scope_tool, read_doc_tool

logger = logging.getLogger(__name__)


class ScopingAgent(ReACTAgent):
    name = "scoping"
    max_iterations = 10
    static_prompt = SCOPING_STATIC
    enable_bash = False
    enable_read_file = False    # use read_doc, not generic read_file; keeps the tool surface tight
    enable_write_file = False
    enable_plan = True          # scoping may want a quick "things to clarify" checklist
    llm_provider = "openai"

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(read_doc_tool(self.name))
        self.register_tool(finalize_scope_tool())

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # If a brief already exists (e.g. user continued a chat, or the
        # orchestrator restarted scoping), don't re-gather — short-circuit.
        existing = self.session.state.get("scope_brief")
        if isinstance(existing, dict) and existing.get("pill"):
            logger.info("scoping.short_circuit existing_pill=%s", existing.get("pill"))
            return AgentResult(output={"scope_brief": existing})

        result = await super().run(task, context)
        # Bubble the brief out so orchestrator can pass it to exploration.
        out = dict(result.output or {})
        out["scope_brief"] = self.session.state.get("scope_brief", {})
        result.output = out
        return result
