"""
services/pipeline.py — Runs the agent pipeline for a session.

Routes:
  - auto (no prefix) → orchestrator decides which agents to call
  - [DIRECT:agent_name] prefix → run that specific agent directly

Currently only the exploration agent is active.
Execution (coding + draft + review) is coming soon.
"""
from __future__ import annotations

import asyncio
import re
import traceback

from core.session import BaseSession as Session
from services.agents.orchestrator import OrchestratorAgent
from services.agents.exploration import ExplorationAgent

AGENTS = {
    "exploration": ExplorationAgent,
}


def _build_task_with_history(session: Session, message: str) -> str:
    """Prepend conversation history to the user's message so the agent
    has context from prior turns in this chat thread."""
    history = session.store.load_chat_history(max_turns=20)
    if not history:
        return message

    # Build a conversation transcript — skip the last user message
    # (it's the current one we're about to send)
    prior = history[:-1] if history and history[-1].get("content") == message else history

    if not prior:
        return message

    lines = ["<conversation_history>"]
    for turn in prior:
        role = turn["role"]
        content = turn["content"].strip()
        if content:
            lines.append(f"[{role}]: {content[:2000]}")
    lines.append("</conversation_history>")
    lines.append("")
    lines.append(f"[user]: {message}")

    return "\n".join(lines)


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Check for [DIRECT:agent] prefix → skip orchestrator
        direct_match = re.match(r'^\[DIRECT:(\w+)\]\s*(.*)', first_message, re.DOTALL)

        if direct_match:
            agent_name = direct_match.group(1)
            task = direct_match.group(2).strip()
            task = _build_task_with_history(session, task)
            print(f"[Pipeline] DIRECT route to: {agent_name}", flush=True)

            if agent_name not in AGENTS:
                await session.send_error(f"Unknown agent: {agent_name}")
                return

            agent = AGENTS[agent_name](session)
            result = await agent.run(task, context={"direct": True})

        else:
            # auto → orchestrator decides
            task = _build_task_with_history(session, first_message)
            exploration = ExplorationAgent(session)

            orchestrator = OrchestratorAgent(session)
            orchestrator.set_agents({
                "exploration": exploration,
            })

            print(f"[Pipeline] Orchestrator mode. Message: {first_message[:100]}", flush=True)
            result = await orchestrator.run(task)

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
