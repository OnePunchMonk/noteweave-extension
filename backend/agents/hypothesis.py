"""
agents/hypothesis.py — Hypothesis agent node.

Wraps noteweave's generate_temp_free_idea() which uses:
  - noteweave/prompts/ideation.py  (SYSTEM_PROMPT_TEMPLATE, IDEA_GENERATION_PROMPT, IDEA_REFLECTION_PROMPT)
  - SemanticScholarSearchTool for literature search
  - AgentAction Pydantic model for structured dispatch

After ideation, generates instructions.md using prompts/coding.py::INSTRUCTIONS_SYSTEM.
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import tempfile

from core.session import registry
from prompts.coding import INSTRUCTIONS_SYSTEM, INSTRUCTIONS_PROMPT_TEMPLATE
from utils.llm_utils import llm_with_tools, _resolve_key

from research.perform_ideation_temp_free import generate_temp_free_idea


async def hypothesis_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner(
        "hypothesis",
        "Searching literature and forming a research hypothesis...",
    )

    requirements = state.get("user_requirements", "")
    use_extractor: bool = state.get("use_extractor", False)
    cycle = state.get("cycle_count", 0)
    prior_feedback = state.get("review_feedback", "")

    # On revision cycles, incorporate reviewer feedback into the workshop description
    workshop_description = requirements
    if cycle > 0 and prior_feedback:
        workshop_description = (
            f"{requirements}\n\n"
            f"## Reviewer Feedback (Cycle {cycle})\n{prior_feedback}\n\n"
            "Refine the hypothesis to address this feedback."
        )

    extractor_note = " (+ deep PDF analysis)" if use_extractor else ""
    await conn.stream_text("hypothesis", f"Searching Semantic Scholar for related work{extractor_note}...\n")

    # generate_temp_free_idea is sync — run in thread pool so we don't block the event loop.
    # Pass per-session keys directly as parameters (no os.environ mutation).
    with tempfile.TemporaryDirectory() as tmp_dir:
        idea_fname = os.path.join(tmp_dir, "ideas.json")

        s2_key     = _resolve_key("s2_api_key", "S2_API_KEY") or None
        client, model = None, "openai/gpt-5.4-nano"

        fn = functools.partial(
            generate_temp_free_idea,
            idea_fname,
            client,
            model,
            workshop_description,
            1,             # max_num_generations
            3,             # num_reflections
            False,         # reload_ideas
            False,         # verbose
            use_extractor, # download PDFs + run deep analysis if user opted in
            s2_key,        # per-session S2 key — no os.environ mutation
        )
        loop = asyncio.get_event_loop()
        ideas: list[dict] = await loop.run_in_executor(None, fn)

    idea = ideas[0] if ideas else {}
    await conn.stream_text(
        "hypothesis",
        f"**Idea:** {idea.get('Title', 'Untitled')}\n\n{idea.get('Abstract', '')}",
    )

    # Build instructions.md — LLM can call run_extractor if user asked for deep PDF analysis
    instructions_prompt = INSTRUCTIONS_PROMPT_TEMPLATE.format(
        idea_json=json.dumps(idea, indent=2)
    )
    extractor_hint = (
        "\n\nIMPORTANT: The user requested deep PDF analysis. "
        "Call run_extractor with the paper IDs from the research to get full-paper analysis "
        "before writing the instructions."
        if use_extractor else ""
    )
    await conn.stream_text("hypothesis", "\n\nGenerating experiment instructions...\n")
    instructions_md, _ = await llm_with_tools(
        prompt=instructions_prompt + extractor_hint,
        system=INSTRUCTIONS_SYSTEM,
        agent="hypothesis",
        conn=conn,
    )

    return {
        **state,
        "idea":                idea,
        "instructions_md":     instructions_md,
        "papers":              [],
        "last_completed_agent": "hypothesis",
        "completed_stages": state.get("completed_stages", []) + ["hypothesis"],
    }
