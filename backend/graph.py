"""
graph.py — LangGraph research pipeline definition.

Pipeline:
  START → orchestrator → planner → hypothesis → coding → draft → reviewer
                                        ↑__________________________________|
                                               (feedback loop, max 3 cycles)

State flows through the graph; each node is an async function that
communicates with the VSCode extension via core.session.registry.
"""
from __future__ import annotations

import os
from typing import TypedDict

os.environ.setdefault("NOTEWEAVE_BACKEND", "closesource")

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph


# ── State definition ───────────────────────────────────────────────────────────

class ResearchState(TypedDict):
    # Identity
    session_id: str
    workspace_path: str

    # Orchestrator output
    conversation_summary: str   # markdown bullet summary written before handing off to planner

    # Planner output
    messages: list[dict]
    user_requirements: str
    use_extractor: bool

    # Hypothesis output
    idea_file_path: str
    idea: dict
    instructions_md: str
    papers: list[dict]

    # Coding output
    dataset_snippet: str        # Python code prepended to run.py for dataset loading
    experiment_dir: str
    experiment_results: dict
    plots: list[str]

    # Draft output
    draft: str

    # Reviewer output
    review_feedback: str
    cycle_count: int
    approved: bool


def initial_state(session_id: str, workspace_path: str, first_message: str) -> ResearchState:
    return ResearchState(
        session_id=session_id,
        workspace_path=workspace_path,
        conversation_summary="",
        messages=[{"role": "user", "content": first_message}],
        user_requirements="",
        use_extractor=False,
        idea_file_path="",
        idea={},
        instructions_md="",
        papers=[],
        dataset_snippet="",
        experiment_dir="",
        experiment_results={},
        plots=[],
        draft="",
        review_feedback="",
        cycle_count=0,
        approved=False,
    )


# ── Routing logic ──────────────────────────────────────────────────────────────

def _route_after_review(state: ResearchState) -> str:
    if state.get("approved") or state.get("cycle_count", 0) >= 3:
        return END
    return "hypothesis"


# ── Graph factory ──────────────────────────────────────────────────────────────

def build_graph():
    """Import agent nodes and compile the graph. Called once at startup."""
    from agents.orchestrator import orchestrator_node
    from agents.planner import planner_node
    from agents.hypothesis import hypothesis_node
    from agents.coding import coding_node
    from agents.draft import draft_node
    from agents.reviewer import reviewer_node

    builder = StateGraph(ResearchState)

    builder.add_node("orchestrator", orchestrator_node)
    builder.add_node("planner",      planner_node)
    builder.add_node("hypothesis",   hypothesis_node)
    builder.add_node("coding",       coding_node)
    builder.add_node("draft",        draft_node)
    builder.add_node("reviewer",     reviewer_node)

    builder.add_edge(START,          "orchestrator")
    builder.add_edge("orchestrator", "planner")
    builder.add_edge("planner",      "hypothesis")
    builder.add_edge("hypothesis", "coding")
    builder.add_edge("coding",     "draft")
    builder.add_edge("draft",      "reviewer")
    builder.add_conditional_edges(
        "reviewer",
        _route_after_review,
        {END: END, "hypothesis": "hypothesis"},
    )

    return builder.compile(checkpointer=MemorySaver())


research_graph = build_graph()
