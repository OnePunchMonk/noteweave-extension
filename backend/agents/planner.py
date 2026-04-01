"""
agents/planner.py — Planner agent node.

Multi-turn conversation (up to 3 turns) to finalize research requirements.
Receives conversation_summary from the orchestrator as pre-context so it
doesn't re-ask questions already answered.
"""
from __future__ import annotations

from core.session import registry
from prompts.planner import planner_system_with_summary
from schemas.planner import PlannerDecision
from utils.llm_utils import llm_structured


async def planner_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("planner", "Finalizing your research specification...")

    history: list[dict] = list(state.get("messages", []))
    conversation_summary: str = state.get("conversation_summary", "")
    system = planner_system_with_summary(conversation_summary)

    user_requirements = ""
    use_extractor = False

    for turn in range(3):  # up to 3 turns — high-level already covered by orchestrator
        if turn == 0:
            # Seed with the conversation summary so planner has full context
            seed_prompt = (
                f"Here is the conversation summary from the user's onboarding:\n\n"
                f"{conversation_summary}\n\n"
                f"Please ask any remaining clarifying questions to finalize the research plan."
                if conversation_summary
                else history[-1]["content"]
            )
            user_msg = seed_prompt
        else:
            await conn.send({"type": "waiting_input"})
            user_msg = await conn.wait_user_message()
            history.append({"role": "user", "content": user_msg})

        decision, history = await llm_structured(
            prompt=user_msg,
            response_model=PlannerDecision,
            system=system,
            history=history[:-1] if turn > 0 else [],
        )

        await conn.stream_text("planner", decision.response)

        if decision.ready:
            user_requirements = decision.requirements
            use_extractor = decision.use_extractor
            break

    # Fallback if LLM never set ready=True
    if not user_requirements:
        user_requirements = conversation_summary or next(
            (m["content"] for m in reversed(history) if m["role"] == "user"), ""
        )

    if use_extractor:
        await conn.stream_text(
            "planner",
            "\n\nDeep PDF analysis enabled — the hypothesis agent will download "
            "and analyse full papers before finalising the idea.",
        )

    return {
        **state,
        "messages": history,
        "user_requirements": user_requirements,
        "use_extractor": use_extractor,
    }
