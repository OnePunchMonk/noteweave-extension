"""
agents/orchestrator.py — Orchestrator ReACT agent.

Routes between specialist agents based on pipeline state.
Handles the cycle: reviewer says "revise" → continuation engine → hypothesis again.
"""
from __future__ import annotations

import json

from core.logger import get_logger
from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import ORCHESTRATOR_STATIC
from services.tools.common import ask_user_tool, chat_tool
from services.tools.routing import route_to_agent_tool, run_continuation_tool

log = get_logger(__name__)


class OrchestratorAgent(ReACTAgent):
    name = "orchestrator"
    max_iterations = 25
    static_prompt = ORCHESTRATOR_STATIC
    enable_bash = False
    enable_read_file = False
    enable_write_file = False
    enable_plan = True  # orchestrator may still want a live checklist for multi-step routing

    def __init__(self, session) -> None:
        super().__init__(session)
        self._agent_registry: dict = {}

        # route_to_agent needs custom execute (accesses agent registry)
        rt = route_to_agent_tool()
        rt.execute = self._route_to_agent
        self.register_tool(rt)

        self.register_tool(run_continuation_tool())
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(chat_tool(self.name))

    def set_agents(self, agents: dict) -> None:
        self._agent_registry = agents

    async def _route_to_agent(self, session, agent: str, task: str = "") -> str:
        # Defensive fallback: if the LLM asks for an agent that doesn't exist
        # (happens when old prompts / stale tool schemas leak through),
        # route to exploration rather than returning an error string that
        # traps the LLM in a retry loop and leaves the client spinning.
        if agent not in self._agent_registry:
            fallback = "exploration"
            if fallback not in self._agent_registry:
                return f"Unknown agent: {agent}. Available: {list(self._agent_registry.keys())}"
            log.warning(
                "orchestrator.route.fallback",
                requested=agent,
                fallback=fallback,
            )
            agent = fallback

        specialist = self._agent_registry[agent]
        result = await specialist.run(task, context=session.state)

        if result.error:
            return f"Agent {agent} failed: {result.error}"

        session.state.update(result.output)

        return f"Agent {agent} completed. Output: {list(result.output.keys())}"

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        state = self.session.state
        state_summary = "\n".join(
            f"- {k}: {'SET' if v else 'empty'}"
            for k, v in state.items()
            if k not in ("paper_records", "review_raw")  # skip verbose
        )
        full_task = f"User message: {task}\n\nCurrent pipeline state:\n{state_summary}"
        return await super().run(full_task, context)
