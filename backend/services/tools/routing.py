"""
services/tools/routing.py — Orchestrator-specific tools: route_to_agent, run_continuation.
"""
from __future__ import annotations

from services.agents.types import Tool


def route_to_agent_tool() -> Tool:
    return Tool(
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
        execute=_route_to_agent_placeholder,
    )


def run_continuation_tool() -> Tool:
    return Tool(
        name="run_continuation",
        description=(
            "Incorporate reviewer feedback when revisions are requested. "
            "Analyzes current progress and decides: advance, retry, tune, pivot, or re-search."
        ),
        parameters={
            "type": "object",
            "properties": {
                "feedback": {"type": "string", "description": "Reviewer feedback to incorporate"},
            },
            "required": ["feedback"],
        },
        execute=_run_continuation,
    )


async def _route_to_agent_placeholder(session, agent: str = "", task: str = "") -> str:
    """Placeholder — the orchestrator overrides this with its own registry-aware version."""
    return f"Error: route_to_agent requires orchestrator context."


async def _run_continuation(session, feedback: str = "") -> str:
    await session.send_stream("orchestrator", "Incorporating reviewer feedback...\n")
    session.state["continuation_feedback"] = feedback
    return f"Route to hypothesis with feedback: {feedback[:200]}"
