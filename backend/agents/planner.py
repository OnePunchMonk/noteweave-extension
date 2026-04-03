"""
agents/planner.py — Planner agent node.

Multi-turn conversation (up to 3 turns) to finalize research requirements.
Receives conversation_summary from the orchestrator as pre-context so it
doesn't re-ask questions already answered.
"""
from __future__ import annotations

from core.session import registry
from prompts.planner import planner_system_with_summary, planner_conversation_system_with_summary
from schemas.planner import PlannerDecision
from utils.llm_utils import llm_with_tools, llm_structured


async def planner_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("planner", "Finalizing your research specification...")

    history: list[dict] = list(state.get("messages", []))
    conversation_summary: str = state.get("conversation_summary", "")
    # Two separate prompts: conversation (no JSON) and routing (JSON schema)
    conv_system    = planner_conversation_system_with_summary(conversation_summary)
    routing_system = planner_system_with_summary(conversation_summary)

    user_requirements = ""
    use_extractor = False

    for turn in range(3):  # up to 3 turns — high-level already covered by orchestrator
        if turn == 0:
            seed_prompt = (
                f"Conversation so far:\n\n{conversation_summary}\n\n"
                f"Check which of the 5 items (topic, dataset, baselines, compute, PDF preference) "
                f"are covered. Ask only about what's missing, or say you have everything."
                if conversation_summary
                else (history[-1]["content"] if history else "What would you like to research?")
            )
            user_msg = seed_prompt
        else:
            await conn.send({"type": "waiting_input"})
            user_msg = await conn.wait_user_message()
            history.append({"role": "user", "content": user_msg})
            # Re-emit banner so the response group appears BELOW the user message in UI
            await conn.agent_banner("planner", "Processing your input...")

        # Stream conversational response (no JSON leaking — uses conversation-only system prompt)
        response_text, _ = await llm_with_tools(
            prompt=user_msg,
            system=conv_system,
            agent="planner",
            conn=conn,
            history=history[:-1] if turn > 0 else [],
        )

        # Silent structured call to check readiness + extract requirements (not streamed)
        routing_prompt = (
            f"Conversation so far:\n{conversation_summary}\n\n"
            f"Planner just said:\n{response_text}\n\n"
            f"Set ready=true ONLY if all five items are now known. "
            f"If ready, write the requirements paragraph. Otherwise ready=false.\n\n"
            f"For use_extractor: default to True if instructions.md was provided or if the "
            f"research involves literature review — only set False if the user explicitly said no."
        )
        decision, history = await llm_structured(
            prompt=routing_prompt,
            response_model=PlannerDecision,
            system=routing_system,
            history=[],  # stateless — just inspecting the response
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
