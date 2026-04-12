"""
services/pipeline.py — Runs the agent pipeline for a session.

Routes:
  - auto (no prefix) → orchestrator decides which agents to call
  - [DIRECT:agent_name] prefix → run that specific agent directly
"""
from __future__ import annotations

import asyncio
import re
import traceback

from core.session import BaseSession as Session
from services.agents.orchestrator import OrchestratorAgent
from services.agents.planner import PlannerAgent
from services.agents.hypothesis import HypothesisAgent
from services.agents.coding import CodingAgent
from services.agents.draft import DraftAgent
from services.agents.reviewer import ReviewerAgent

AGENTS = {
    "planner": PlannerAgent,
    "hypothesis": HypothesisAgent,
    "coding": CodingAgent,
    "draft": DraftAgent,
    "reviewer": ReviewerAgent,
}


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Check for [DIRECT:agent] prefix → skip orchestrator
        direct_match = re.match(r'^\[DIRECT:(\w+)\]\s*(.*)', first_message, re.DOTALL)

        if direct_match:
            agent_name = direct_match.group(1)
            task = direct_match.group(2).strip()
            print(f"[Pipeline] DIRECT route to: {agent_name}", flush=True)

            if agent_name not in AGENTS:
                await session.send_error(f"Unknown agent: {agent_name}")
                return

            agent = AGENTS[agent_name](session)
            result = await agent.run(task, context={"direct": True})

        else:
            # auto → orchestrator decides
            planner = PlannerAgent(session)
            hypothesis = HypothesisAgent(session)
            coding = CodingAgent(session)
            draft = DraftAgent(session)
            reviewer = ReviewerAgent(session)

            orchestrator = OrchestratorAgent(session)
            orchestrator.set_agents({
                "planner": planner,
                "hypothesis": hypothesis,
                "coding": coding,
                "draft": draft,
                "reviewer": reviewer,
            })

            print(f"[Pipeline] Orchestrator mode. Message: {first_message[:100]}", flush=True)
            result = await orchestrator.run(first_message)

        if result.error:
            await session.send_error(result.error)
        else:
            await session.send_done("Complete.")

    except asyncio.CancelledError:
        pass
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[Pipeline] error:\n{tb}", flush=True)
        await session.send_error(f"{type(exc).__name__}: {exc}")
