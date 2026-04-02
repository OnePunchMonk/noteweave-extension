"""
graph.py — LangGraph multi-agent research pipeline.

Topology (hub-and-spoke / supervisor pattern):

  START → supervisor ──(conditional)──► planner ─┐
                                     ► hypothesis ┤
                                     ► coding     ├──► supervisor (loop)
                                     ► draft      ┤
                                     ► reviewer   ┘
                                     ► END

The supervisor (orchestrator) is the routing brain.  It reads the current
pipeline state (what agents have run, what's still missing) plus any user
message and decides which specialist agent to invoke next.  Every agent
returns control to the supervisor after it finishes.
"""
from __future__ import annotations

import os
from typing import TypedDict

os.environ.setdefault("NOTEWEAVE_BACKEND", "closesource")

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph


# ── State ──────────────────────────────────────────────────────────────────────

class ResearchState(TypedDict):
    # Identity
    session_id:    str
    workspace_path: str

    # Supervisor routing
    next_agent:            str        # supervisor's latest routing decision
    last_completed_agent:  str        # which agent just finished (read by supervisor)
    completed_stages:      list[str]  # all agents that have run at least once

    # Conversation (used by supervisor + planner)
    messages:          list[dict]
    user_requirements: str
    use_extractor:     bool

    # Hypothesis output
    idea:            dict
    instructions_md: str
    papers:          list[dict]

    # Coding output
    dataset_snippet:    str
    experiment_dir:     str
    experiment_results: dict
    plots:              list[str]

    # Draft output
    draft: str

    # Reviewer output
    review_feedback: str
    cycle_count:     int
    approved:        bool


def initial_state(session_id: str, workspace_path: str, first_message: str) -> ResearchState:
    return ResearchState(
        session_id=session_id,
        workspace_path=workspace_path,
        next_agent="",
        last_completed_agent="",
        completed_stages=[],
        messages=[{"role": "user", "content": first_message}],
        user_requirements="",
        use_extractor=False,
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


# ── Routing ────────────────────────────────────────────────────────────────────

def _route_from_supervisor(state: ResearchState) -> str:
    """Read the supervisor's decision and map it to a graph node."""
    target = state.get("next_agent", "end")
    valid  = {"planner", "hypothesis", "coding", "draft", "reviewer"}
    return target if target in valid else END


# ── Graph factory ──────────────────────────────────────────────────────────────

def build_graph():
    from agents.orchestrator import supervisor_node
    from agents.planner     import planner_node
    from agents.hypothesis  import hypothesis_node
    from agents.coding      import coding_node
    from agents.draft       import draft_node
    from agents.reviewer    import reviewer_node

    b = StateGraph(ResearchState)

    b.add_node("supervisor",  supervisor_node)
    b.add_node("planner",     planner_node)
    b.add_node("hypothesis",  hypothesis_node)
    b.add_node("coding",      coding_node)
    b.add_node("draft",       draft_node)
    b.add_node("reviewer",    reviewer_node)

    # Entry point
    b.add_edge(START, "supervisor")

    # Supervisor → any agent (conditional) or END
    b.add_conditional_edges(
        "supervisor",
        _route_from_supervisor,
        {
            "planner":    "planner",
            "hypothesis": "hypothesis",
            "coding":     "coding",
            "draft":      "draft",
            "reviewer":   "reviewer",
            END:           END,
        },
    )

    # Every agent returns to supervisor
    for agent in ("planner", "hypothesis", "coding", "draft", "reviewer"):
        b.add_edge(agent, "supervisor")

    return b.compile(checkpointer=MemorySaver())


research_graph = build_graph()
