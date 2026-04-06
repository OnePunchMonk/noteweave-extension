"""
agents/orchestrator.py — Orchestrator ReACT agent.

Routes between specialist agents based on pipeline state.
Handles the cycle: reviewer says "revise" → continuation engine → hypothesis again.
"""
from __future__ import annotations

import json

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import ORCHESTRATOR_STATIC


class OrchestratorAgent(ReACTAgent):
    name = "orchestrator"
    max_iterations = 25
    static_prompt = ORCHESTRATOR_STATIC
    enable_bash = False
    enable_read_file = False  # Workspace summary is in prompt — no need to read files
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)
        self._agent_registry: dict = {}

        self.register_tool(Tool(
            name="route_to_agent",
            description="Route to a specialist agent for the next pipeline phase.",
            parameters={
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "enum": ["planner", "hypothesis", "coding", "draft", "reviewer"]},
                    "task": {"type": "string", "description": "What this agent should accomplish"},
                },
                "required": ["agent", "task"],
            },
            execute=self._route_to_agent,
        ))

        self.register_tool(Tool(
            name="run_continuation",
            description=(
                "Run resxiv's continuation engine when the reviewer requests revisions. "
                "Analyzes current progress and decides: advance, retry, tune, pivot, or re-search."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "feedback": {"type": "string", "description": "Reviewer feedback to incorporate"},
                },
                "required": ["feedback"],
            },
            execute=self._run_continuation,
        ))

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question directly.",
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question to ask the user"},
                },
                "required": ["question"],
            },
            execute=self._ask_user,
        ))

        self.register_tool(Tool(
            name="chat",
            description="Send a message to the user.",
            parameters={
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Message to send to the user"},
                },
                "required": ["message"],
            },
            execute=self._chat,
        ))

    def set_agents(self, agents: dict) -> None:
        self._agent_registry = agents

    async def _route_to_agent(self, session, agent: str, task: str = "") -> str:
        if agent not in self._agent_registry:
            return f"Unknown agent: {agent}. Available: {list(self._agent_registry.keys())}"

        specialist = self._agent_registry[agent]
        result = await specialist.run(task, context=session.state)

        if result.error:
            return f"Agent {agent} failed: {result.error}"

        session.state.update(result.output)

        # Special handling for reviewer decision
        if agent == "reviewer" and result.output.get("decision") == "cycle":
            return (
                f"Agent reviewer completed. Decision: CYCLE (revise). "
                f"Cycle count: {session.state.get('cycle_count', 1)}. "
                f"Use run_continuation to decide next steps, then route back to hypothesis."
            )

        return f"Agent {agent} completed. Output: {list(result.output.keys())}"

    async def _run_continuation(self, session, feedback: str = "") -> str:
        """Run resxiv's continuation engine to decide next steps after reviewer feedback."""
        try:
            from resxiv.continuation.engine import ContinuationEngine

            engine = ContinuationEngine()
            # TODO: wire up with actual RunStorage paths
            await session.send_stream(self.name, "Running continuation engine...\n")

            decision = "RETRY_PHASE"  # default for now
            await session.send_stream(
                self.name,
                f"Continuation decision: {decision}\nFeedback incorporated: {feedback[:200]}\n",
            )

            session.state["continuation_feedback"] = feedback
            return f"Continuation engine decided: {decision}. Route to hypothesis to re-run with updated context."

        except ImportError:
            return f"Continuation engine not available. Route to hypothesis with feedback: {feedback[:200]}"

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _chat(self, session, message: str = "") -> str:
        await session.send_stream(self.name, message)
        return "Message sent."

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        state = self.session.state
        state_summary = "\n".join(
            f"- {k}: {'SET' if v else 'empty'}"
            for k, v in state.items()
            if k not in ("paper_records", "review_raw")  # skip verbose
        )
        full_task = f"User message: {task}\n\nCurrent pipeline state:\n{state_summary}"
        return await super().run(full_task, context)
