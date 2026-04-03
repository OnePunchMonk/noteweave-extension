"""
agents/draft.py — Draft agent node.

Writes the paper section-by-section using the same approach as
noteweave/perform_sectional_writeup.py:
  1. Plan which sections are needed (SECTION_PLAN_SYSTEM/PROMPT)
  2. Write each section in order, passing prior sections as context
  3. Stream each completed section to the extension

Outputs LaTeX bodies per section assembled into a full draft string.
"""
from __future__ import annotations

import json
import re

from core.session import registry
from prompts.draft import (
    SECTION_PLAN_SYSTEM,
    SECTION_PLAN_PROMPT,
    SECTION_WRITE_SYSTEM,
    SECTION_WRITE_PROMPT,
)
from utils.llm_utils import llm_response, llm_with_tools


async def draft_node(state: dict) -> dict:
    conn = registry[state["session_id"]]
    await conn.agent_banner("draft", "Writing the research paper section by section...")

    idea = state.get("idea", {})
    instructions_md = state.get("instructions_md", "")
    experiment_results = state.get("experiment_results", {})
    plots = state.get("plots", [])

    idea_text = _idea_to_markdown(idea, instructions_md)
    summaries = json.dumps(experiment_results, indent=2)
    plot_list = "\n".join(plots) if plots else "No figures available."

    # Step 1 — plan sections
    await conn.stream_text("draft", "Planning paper sections...\n")
    plan_prompt = SECTION_PLAN_PROMPT.format(
        idea_text=idea_text,
        summaries=summaries,
        plot_list=plot_list,
    )
    plan_response, _ = await llm_response(prompt=plan_prompt, system=SECTION_PLAN_SYSTEM)
    plan = _parse_json(plan_response) or _default_plan()
    await conn.stream_text("draft", f"Sections planned: {[s['section_title'] for s in plan]}\n\n")

    # Step 2 — write each section
    written: dict[str, str] = {}
    full_latex_parts: list[str] = []

    for section in plan:
        key = section.get("section_key", "")
        title = section.get("section_title", key)
        description = section.get("description", "")
        depends_on = section.get("depends_on", [])

        await conn.stream_text("draft", f"\n### {title}\n")

        prior_sections = "\n\n".join(
            f"### {dep}\n{written[dep]}"
            for dep in depends_on
            if dep in written
        ) or "None."

        write_prompt = SECTION_WRITE_PROMPT.format(
            section_title=title,
            section_description=description,
            idea_text=idea_text,
            summaries=summaries,
            plot_list=plot_list,
            prior_sections=prior_sections,
        )
        # Stream each section token-by-token (with tool use for workspace reads)
        section_text, _ = await llm_with_tools(
            prompt=write_prompt,
            system=SECTION_WRITE_SYSTEM,
            agent="draft",
            conn=conn,
        )
        body = _extract_latex(section_text)
        written[key] = body

        # Also send a structured draft_section event for the UI panel
        await conn.send({
            "type": "draft_section",
            "section_key": key,
            "section_title": title,
            "content": body,
        })

        label = section.get("label", f"sec:{key}")
        full_latex_parts.append(
            f"\\section{{{title}}}\\label{{{label}}}\n{body}"
        )

    full_draft = "\n\n".join(full_latex_parts)
    await conn.stream_text("draft", "\nPaper draft complete.\n")

    return {
        **state,
        "draft": full_draft,
        "last_completed_agent": "draft",
        "completed_stages": state.get("completed_stages", []) + ["draft"],
    }


# ── Helpers ────────────────────────────────────────────────────────────────────

def _idea_to_markdown(idea: dict, instructions_md: str) -> str:
    return (
        f"# {idea.get('Title', 'Untitled')}\n\n"
        f"**Hypothesis:** {idea.get('Short_Hypothesis', '')}\n\n"
        f"**Abstract:** {idea.get('Abstract', '')}\n\n"
        f"**Related Work:** {idea.get('Related_Work', '')}\n\n"
        f"## Experiment Instructions\n{instructions_md}"
    )


def _parse_json(text: str):
    match = re.search(r"```json\s*(.*?)```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _extract_latex(text: str) -> str:
    match = re.search(r"```latex\s*(.*?)```", text, re.DOTALL)
    return match.group(1).strip() if match else text.strip()


def _default_plan() -> list[dict]:
    return [
        {"section_key": "abstract",      "section_title": "Abstract",        "label": "sec:abstract",    "depends_on": [],                          "description": "Brief overview of the paper.",          "is_appendix": False},
        {"section_key": "introduction",  "section_title": "Introduction",    "label": "sec:intro",       "depends_on": [],                          "description": "Motivation and contributions.",         "is_appendix": False},
        {"section_key": "related_work",  "section_title": "Related Work",    "label": "sec:related",     "depends_on": ["introduction"],            "description": "Literature context.",                   "is_appendix": False},
        {"section_key": "method",        "section_title": "Method",          "label": "sec:method",      "depends_on": ["introduction"],            "description": "Technical approach.",                   "is_appendix": False},
        {"section_key": "experiments",   "section_title": "Experiments",     "label": "sec:experiments", "depends_on": ["method"],                  "description": "Setup, results, and analysis.",         "is_appendix": False},
        {"section_key": "conclusion",    "section_title": "Conclusion",      "label": "sec:conclusion",  "depends_on": ["introduction", "experiments"], "description": "Summary and future work.",           "is_appendix": False},
    ]
