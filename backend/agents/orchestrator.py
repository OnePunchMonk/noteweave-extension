"""
agents/orchestrator.py — Supervisor / routing brain.

Sits at every junction of the pipeline (START and after each agent).
Reads the current state, optionally interacts with the user, then decides
which specialist agent to call next (or ends the session).

Hub-and-spoke topology:
  START → supervisor ──► planner ─┐
                      ──► hypothesis ─┤
                      ──► coding ─────┤──► supervisor (loop)
                      ──► draft ──────┤
                      ──► reviewer ───┘
                      ──► END
"""
from __future__ import annotations

import os

from core.session import registry
from prompts.orchestrator import SUPERVISOR_SYSTEM
from schemas.orchestrator import SupervisorDecision
from utils.llm_utils import llm_structured, llm_with_tools

MAX_WAIT_TURNS = 15  # safety cap on the inner conversation loop


def _load_instructions(workspace_path: str) -> str:
    """Read instructions.md from the workspace if it exists (server-side shortcut)."""
    if not workspace_path:
        return ""
    path = os.path.join(workspace_path, "instructions.md")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(6000)
    except OSError:
        return ""


def _state_summary(state: dict) -> str:
    """Build a compact plain-text summary of pipeline progress for the supervisor LLM."""
    done = set(state.get("completed_stages", []))
    lines = ["## Pipeline state (use completed_stages as ground truth)"]
    lines.append(f"- planner    : {'✓ ran' if 'planner'    in done else '✗ not run'}")
    lines.append(f"- hypothesis : {'✓ ran' if 'hypothesis' in done else '✗ not run'}")
    lines.append(f"- coding     : {'✓ ran' if 'coding'     in done else '✗ not run'}")
    lines.append(f"- draft      : {'✓ ran' if 'draft'      in done else '✗ not run'}")

    if "reviewer" in done:
        approved = state.get("approved", False)
        cycles   = state.get("cycle_count", 0)
        lines.append(f"- reviewer   : ✓ ran  (approved={approved}, cycles={cycles})")
    else:
        lines.append("- reviewer   : ✗ not run")

    last = state.get("last_completed_agent", "")
    if last:
        lines.append(f"\nLast completed agent: {last}  ← route to the NEXT stage, not back to this one")

    return "\n".join(lines)


async def supervisor_node(state: dict) -> dict:
    conn      = registry[state["session_id"]]
    history   = list(state.get("messages", []))
    last_done = state.get("last_completed_agent", "")

    # Show the agent banner only on first entry (no agent has run yet)
    if not last_done and not state.get("user_requirements"):
        await conn.agent_banner("orchestrator", "Hello! I'm NoteWeave — your AI research supervisor.")

    state_ctx = _state_summary(state)

    for _ in range(MAX_WAIT_TURNS):
        # ── Determine the "input" for this supervisor turn ────────────────────
        if last_done:
            # An agent just finished — build a synthetic system message so the
            # supervisor LLM knows what happened without requiring user input.
            user_msg = f"[PIPELINE] {last_done} agent completed.\n\n{state_ctx}"
            last_done = ""          # consume so we don't repeat
        elif not history or history[-1].get("role") == "assistant":
            # We need a real user message before we can decide anything
            await conn.send({"type": "waiting_input"})
            raw = await conn.wait_user_message()
            history.append({"role": "user", "content": raw})
            user_msg = raw
        else:
            user_msg = history[-1]["content"]

        # ── On session_init just greet and wait — no LLM routing needed ──────
        if user_msg == "[SYSTEM: session_init]":
            # Scan workspace for instructions.md so we can hint the user
            instr_hint = _load_instructions(conn.workspace_path)
            greeting = (
                "Hey! I'm NoteWeave — your AI research assistant.\n\n"
                "Tell me what you'd like to research and I'll search the literature, "
                "run experiments, and draft a paper for you."
            )
            if instr_hint:
                greeting += f"\n\n📋 Found `instructions.md` in your workspace — I'll use it as context."
            await conn.stream_text("orchestrator", greeting)
            if instr_hint:
                history = [{"role": "system", "content": f"Workspace instructions.md:\n{instr_hint}"}]
            await conn.send({"type": "waiting_input"})
            raw = await conn.wait_user_message()
            history.append({"role": "user", "content": raw})
            user_msg = raw

        # ── Emit a fresh banner BEFORE responding so the response group
        #    appears BELOW the user's message in the UI (ordering fix) ─────────
        await conn.agent_banner("orchestrator", "thinking…")

        # ── Use tools to handle file reads / workspace exploration if needed ──
        # Then do a compact structured call for routing decision only.
        tool_response, history = await llm_with_tools(
            prompt=f"{state_ctx}\n\nUser: {user_msg}",
            system=SUPERVISOR_SYSTEM,
            agent="orchestrator",
            conn=conn,
            history=history[:-1] if history and history[-1].get("role") == "user" else history,
        )

        # ── Structured routing call (compact, uses tool_response as context) ──
        routing_prompt = (
            f"{state_ctx}\n\n"
            f"My response to the user: {tool_response or '(none)'}\n\n"
            f"Based on this, what is next_agent? (respond field should be empty string "
            f"since I already streamed the response)"
        )
        decision, _ = await llm_structured(
            prompt=routing_prompt,
            response_model=SupervisorDecision,
            system=SUPERVISOR_SYSTEM,
        )
        # Don't re-stream decision.response — already streamed by llm_with_tools above

        if decision.next_agent != "wait":
            break

        # next_agent == "wait" — loop and collect the user's reply

    # Safety: if we exhausted MAX_WAIT_TURNS without routing, end gracefully
    next_agent = decision.next_agent if decision.next_agent != "wait" else "end"

    # Write a session summary file to the workspace when first handing off to planner
    if next_agent == "planner" and not state.get("user_requirements"):
        summary_lines = [m["content"] for m in history if m.get("role") == "user"]
        summary = "\n\n".join(summary_lines[:3])
        await conn.send({
            "type": "write_file",
            "path": "conversation_summary.md",
            "content": f"# Research Session Context\n\n{summary}\n",
        })

    return {
        **state,
        "messages":             history,
        "next_agent":           next_agent,
        "last_completed_agent": "",   # clear so next supervisor turn starts clean
    }
