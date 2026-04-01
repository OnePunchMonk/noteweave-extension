"""
agents/orchestrator.py — Orchestrator agent node.

Sits at START of the pipeline. Handles:
  - Greeting and answering questions about NoteWeave
  - Understanding the user's research intent via natural conversation
  - Asking the user to explicitly confirm they want to start the pipeline
  - Writing a conversation_summary.md which the planner uses as pre-context

Transitions to the planner node only after the user says yes.
"""
from __future__ import annotations

from core.session import registry
from prompts.orchestrator import ORCHESTRATOR_SYSTEM
from schemas.orchestrator import OrchestratorDecision
from utils.llm_utils import llm_structured

MAX_TURNS = 10  # safety limit — orchestrator should hand off well before this


async def orchestrator_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("orchestrator", "Hello! I'm NoteWeave — your AI research assistant.")

    history: list[dict] = list(state.get("messages", []))
    conversation_summary = ""

    for turn in range(MAX_TURNS):
        if turn == 0:
            # First user message is already in state
            user_msg = history[-1]["content"]
        else:
            await conn.send({"type": "waiting_input"})
            user_msg = await conn.wait_user_message()
            history.append({"role": "user", "content": user_msg})

        decision, history = await llm_structured(
            prompt=user_msg,
            response_model=OrchestratorDecision,
            system=ORCHESTRATOR_SYSTEM,
            history=history[:-1],
        )

        await conn.stream_text("orchestrator", decision.response)

        if decision.ready_to_research:
            conversation_summary = decision.summary
            break

    # Write conversation_summary.md to the workspace so the user can read it
    if conversation_summary:
        await conn.send({
            "type": "write_file",
            "path": "conversation_summary.md",
            "content": f"# Research Session Summary\n\n{conversation_summary}\n",
        })
        await conn.stream_text(
            "orchestrator",
            "\n\nGreat — starting the research pipeline now...",
        )

    return {
        **state,
        "messages": history,
        "conversation_summary": conversation_summary,
    }
