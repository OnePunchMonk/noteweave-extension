"""
agents/reviewer.py — Reviewer agent node.

Uses the same NeurIPS review rubric from noteweave/prompts/review.py.
Runs 2 reflection rounds (same pattern as perform_llm_review.py).

After generating a structured review, sends it to the extension and
waits for the user to decide: approve (END) or cycle (back to hypothesis).
"""
from __future__ import annotations

import json
import re

from core.session import registry
from prompts.reviewer import (
    REVIEWER_SYSTEM_NEG,
    NEURIPS_FORM,
    REVIEWER_REFLECTION_PROMPT,
    REVIEW_PROMPT_TEMPLATE,
)
from utils.llm_utils import llm_response, llm_with_tools

NUM_REFLECTIONS = 2


async def reviewer_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("reviewer", "Reviewing the paper draft...")

    draft = state.get("draft", "")
    experiment_results = state.get("experiment_results", {})
    cycle_count = state.get("cycle_count", 0)

    results_json = json.dumps(experiment_results, indent=2)

    # Initial review — stream token by token
    review_prompt = REVIEW_PROMPT_TEMPLATE.format(
        draft=draft,
        results_json=results_json,
        neurips_form=NEURIPS_FORM,
    )
    review_text, history = await llm_with_tools(
        prompt=review_prompt,
        system=REVIEWER_SYSTEM_NEG,
        agent="reviewer",
        conn=conn,
    )

    # Reflection rounds
    for round_idx in range(1, NUM_REFLECTIONS + 1):
        reflection_prompt = REVIEWER_REFLECTION_PROMPT.format(
            current_round=round_idx,
            num_reflections=NUM_REFLECTIONS,
        )
        review_text, history = await llm_with_tools(
            prompt=reflection_prompt,
            system=REVIEWER_SYSTEM_NEG,
            agent="reviewer",
            conn=conn,
            history=history,
        )
        if "I am done" in review_text:
            break

    # Parse the JSON review block and send structured summary
    review_json = _extract_review_json(review_text)
    feedback = _format_feedback(review_text, review_json)

    # Ask user: continue another cycle or accept?
    decision_str = review_json.get("Decision", "Reject") if review_json else "Reject"
    ask_continue = decision_str.lower() != "accept"

    await conn.send({
        "type": "review",
        "feedback": feedback,
        "review_json": review_json,
        "ask_continue": ask_continue,
    })

    if ask_continue:
        await conn.stream_text("reviewer", "\nWaiting for your decision: approve or run another cycle...")
        decision = await conn.wait_approval()
        approved = decision == "approve"
    else:
        approved = True

    return {
        **state,
        "review_feedback":      feedback,
        "cycle_count":          cycle_count + 1,
        "approved":             approved,
        "last_completed_agent": "reviewer",
        "completed_stages": state.get("completed_stages", []) + ["reviewer"],
    }


# ── Helpers ────────────────────────────────────────────────────────────────────

def _extract_review_json(text: str) -> dict | None:
    match = re.search(r"```json\s*(.*?)```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass
    return None


def _format_feedback(raw_text: str, review_json: dict | None) -> str:
    if not review_json:
        return raw_text
    lines = [
        f"**Overall Score:** {review_json.get('Overall', '?')}/10",
        f"**Decision:** {review_json.get('Decision', '?')}",
        f"\n**Summary:** {review_json.get('Summary', '')}",
        "\n**Strengths:**",
        *[f"- {s}" for s in review_json.get("Strengths", [])],
        "\n**Weaknesses:**",
        *[f"- {w}" for w in review_json.get("Weaknesses", [])],
        "\n**Questions for authors:**",
        *[f"- {q}" for q in review_json.get("Questions", [])],
    ]
    return "\n".join(lines)
