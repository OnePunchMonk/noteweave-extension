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
from utils.llm_utils import llm_with_tools, llm_structured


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
            # Seed with the conversation summary so planner has full context.
            # Instruct the LLM to check what is already covered before asking anything.
            seed_prompt = (
                f"Conversation summary:\n\n{conversation_summary}\n\n"
                f"Check the summary against the five required items (topic, dataset, baselines, "
                f"compute, PDF preference). If all are covered, set ready=true immediately and "
                f"write the requirements paragraph — ask nothing. "
                f"If any item is missing, ask only about those gaps."
                if conversation_summary
                else history[-1]["content"]
            )
            user_msg = seed_prompt
        else:
            await conn.send({"type": "waiting_input"})
            user_msg = await conn.wait_user_message()
            history.append({"role": "user", "content": user_msg})

        # Stream the visible response (with tool use) token-by-token first
        response_text, _ = await llm_with_tools(
            prompt=user_msg,
            system=system,
            agent="planner",
            conn=conn,
            history=history[:-1] if turn > 0 else [],
        )

        # Then do a structured call to check readiness and extract requirements
        # (compact prompt — just the streamed response + state check)
        routing_prompt = (
            f"You just responded to the user with:\n\n{response_text}\n\n"
            f"Based on that response and the context, fill in the PlannerDecision fields. "
            f"Set ready=true only if you have all five items from the system prompt. "
            f"Copy your response text into the response field."
        )
        decision, history = await llm_structured(
            prompt=routing_prompt,
            response_model=PlannerDecision,
            system=system,
            history=history[:-1] if turn > 0 else [],
        )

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
        "messages":            history,
        "user_requirements":   user_requirements,
        "use_extractor":       use_extractor,
        "last_completed_agent": "planner",
        "completed_stages": state.get("completed_stages", []) + ["planner"],
    }
