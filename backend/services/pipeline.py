"""
services/pipeline.py — Runs the agent pipeline for a session.

Routes:
  - auto (no prefix) → orchestrator decides which agents to call
  - [DIRECT:agent_name] prefix → run that specific agent directly

Exploration is the default specialist. Execution is a stub entrypoint for
coding / experiments (see agents/execution.py); orchestrator still routes
only to exploration until that is extended.
"""
from __future__ import annotations

import asyncio
import re
import traceback

from core.logger import get_logger
from core.session import BaseSession as Session
from services.agents.orchestrator import OrchestratorAgent
from services.agents.exploration import ExplorationAgent
from services.agents.scoping import ScopingAgent

log = get_logger(__name__)

# Single user-facing message for ANY backend-side failure. Real exception
# details only ever go to logs (log.error / log.exception). The user must
# never see internal class names, prompt fragments, file paths, or LLM
# error bodies — those have leaked sensitive content in past incidents.
SAFE_USER_ERROR_MESSAGE = (
    "There was an error on our side. Please contact "
    "contact@noteweave.io or yashwardhan@resxiv.com with a screenshot."
)

# Execution graph deps (langgraph/langchain-core) load inside execution.py at run() time.
_DIRECT_AGENT_NAMES = frozenset({"scoping", "exploration", "execution", "smart_coding"})


def _make_direct_agent(name: str, session: Session):
    if name == "scoping":
        # User picked /scope explicitly — run the scoping agent directly so
        # it can emit its questionnaire (ask_user_batch) instead of having
        # the orchestrator reroute to exploration → search_papers.
        return ScopingAgent(session)
    if name == "exploration":
        return ExplorationAgent(session)
    if name == "execution":
        from services.agents.execution import ExecutionAgent

        return ExecutionAgent(session)
    if name == "smart_coding":
        from services.agents.smart_coding import SmartCodingAgent

        return SmartCodingAgent(session)
    raise KeyError(name)


def _build_task_with_history(session: Session, message: str) -> str:
    """Prepend conversation history to the user's message so the agent
    has context from prior turns in this chat thread.

    If the session has been compacted (session.state['history_summary'] is
    set), the summary replaces older turns at the START of the history
    block, then we include only the most recent literal turns. This keeps
    the prompt small after long conversations.
    """
    history = session.store.load_chat_history(max_turns=20)
    summary = (session.state.get("history_summary") or "").strip()

    if not history and not summary:
        return message

    # Skip the last user message (it's the current one we're about to send)
    prior = history[:-1] if history and history[-1].get("content") == message else history

    # Post-compaction shape: summary at top + a small tail of recent turns.
    # Pre-compaction shape: full prior history block (existing behavior).
    if summary:
        recent = prior[-2:] if len(prior) >= 2 else prior
        lines = ["<conversation_history>"]
        lines.append(f"[summary of earlier turns]: {summary}")
        for turn in recent:
            role = turn["role"]
            content = (turn["content"] or "").strip()
            if content:
                lines.append(f"[{role}]: {content[:2000]}")
        lines.append("</conversation_history>")
        lines.append("")
        lines.append(f"[user]: {message}")
        return "\n".join(lines)

    if not prior:
        return message

    lines = ["<conversation_history>"]
    for turn in prior:
        role = turn["role"]
        content = turn["content"].strip()
        if content:
            lines.append(f"[{role}]: {content[:2000]}")
    lines.append("</conversation_history>")
    lines.append("")
    lines.append(f"[user]: {message}")

    return "\n".join(lines)


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Check for [DIRECT:agent] prefix → skip orchestrator
        direct_match = re.match(r'^\[DIRECT:(\w+)\]\s*(.*)', first_message, re.DOTALL)

        if direct_match:
            agent_name = direct_match.group(1)
            task = direct_match.group(2).strip()
            task = _build_task_with_history(session, task)
            log.info("pipeline.route", mode="direct", agent=agent_name)

            if agent_name not in _DIRECT_AGENT_NAMES:
                # Defensive: old extension state can pin target_agent to agents
                # that no longer exist (planner/reviewer/etc). Fall back to
                # exploration rather than erroring — same policy as the
                # orchestrator's router.
                fallback = "exploration"
                if fallback not in _DIRECT_AGENT_NAMES:
                    log.error("pipeline.route.unknown_agent", requested=agent_name)
                    await session.send_error(SAFE_USER_ERROR_MESSAGE)
                    return
                log.warning(
                    "pipeline.route.fallback",
                    requested=agent_name,
                    fallback=fallback,
                )
                agent_name = fallback

            agent = _make_direct_agent(agent_name, session)
            result = await agent.run(task, context={"direct": True})

        else:
            # auto → orchestrator decides
            task = _build_task_with_history(session, first_message)
            orchestrator = OrchestratorAgent(session)
            orchestrator.set_agents({
                "scoping": ScopingAgent(session),
                "exploration": ExplorationAgent(session),
            })

            log.info("pipeline.route", mode="orchestrator", preview=first_message[:120])
            result = await orchestrator.run(task)

        if result.error:
            # Log the real agent error for ops; show the user only the
            # safe canonical message (agent.error often contains LLM body
            # text or partial tool arguments — must not propagate).
            log.error("pipeline.agent_error", error=str(result.error)[:500])
            await session.send_error(SAFE_USER_ERROR_MESSAGE)
        else:
            await session.send_done("Complete.")

    except asyncio.CancelledError:
        pass
    except Exception as exc:
        tb = traceback.format_exc()
        log.error(
            "pipeline.exception",
            error_type=type(exc).__name__,
            error=str(exc),
            traceback=tb,
        )
        # Never leak the exception class or message — those have surfaced
        # prompt fragments, API keys, and LLM rejection messages in past
        # incidents. The traceback is in the log line above.
        await session.send_error(SAFE_USER_ERROR_MESSAGE)
