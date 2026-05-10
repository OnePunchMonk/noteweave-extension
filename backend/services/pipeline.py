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


def _build_history_context(session: Session, message: str) -> dict:
    """Return prior turns + compaction summary for the agent loops to seed
    `messages` with proper multi-turn alternation.

    Returns a dict with:
      - "current_message": the user's literal current message (unchanged)
      - "prior_turns":     list[{role, content}] of earlier turns (capped/truncated)
      - "summary":         compaction summary text (may be "")

    The agent loops (`_run_openai`, `_run_anthropic`) consume this via the
    `context` kwarg passed to `agent.run()` so prior turns become real
    user/assistant messages instead of one big user blob.
    """
    history = session.store.load_chat_history(max_turns=20)
    summary = (session.state.get("history_summary") or "").strip()

    # Skip the last user message — it's the current one we're about to send.
    # Match on (role=user) AND a normalized content compare, so trailing
    # whitespace or newline differences from rehydrate paths don't cause
    # the current turn to be duplicated in history.
    prior = history
    if history:
        last = history[-1]
        if last.get("role") == "user":
            last_content = (last.get("content") or "").strip()
            if last_content == message.strip():
                prior = history[:-1]

    # Post-compaction: keep more recent turns verbatim (8 instead of 2). The
    # summary covers the deep tail; recent intent must NOT get smeared into
    # 3rd-person prose, so we keep it as actual turns.
    if summary:
        prior = prior[-8:] if len(prior) > 8 else prior

    # Truncate per-turn content. Older turns get harder caps; the most recent
    # turn keeps more of its assistant answer for grounding.
    PER_TURN_CAP_RECENT = 1500
    PER_TURN_CAP_OLD = 600
    cleaned: list[dict] = []
    for i, turn in enumerate(prior):
        role = turn.get("role") or "user"
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        # Last 2 turns get the larger cap; earlier kept turns get the smaller cap.
        cap = PER_TURN_CAP_RECENT if i >= len(prior) - 2 else PER_TURN_CAP_OLD
        if len(content) > cap:
            content = content[:cap].rstrip() + "…"
        cleaned.append({"role": role, "content": content})

    return {
        "current_message": message,
        "prior_turns": cleaned,
        "summary": summary,
    }


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Check for [DIRECT:agent] prefix → skip orchestrator
        direct_match = re.match(r'^\[DIRECT:(\w+)\]\s*(.*)', first_message, re.DOTALL)

        if direct_match:
            agent_name = direct_match.group(1)
            task = direct_match.group(2).strip()
            history_ctx = _build_history_context(session, task)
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
            result = await agent.run(task, context={
                "direct": True,
                "_history_turns": history_ctx["prior_turns"],
                "_history_summary": history_ctx["summary"],
                "_user_instruction": history_ctx["current_message"],
            })

        else:
            # auto → orchestrator decides
            history_ctx = _build_history_context(session, first_message)
            # Stash the literal user message on session.state so the
            # orchestrator's `_route_to_agent` can forward it to specialists
            # (otherwise the specialist only sees the LLM's paraphrase).
            session.state["_last_user_message"] = first_message
            # Clear any stale handoff_brief left over from a previous turn —
            # it's a per-turn relay between consecutive _route_to_agent calls,
            # not a session-wide value.
            session.state.pop("_last_handoff_brief", None)
            orchestrator = OrchestratorAgent(session)
            orchestrator.set_agents({
                "scoping": ScopingAgent(session),
                "exploration": ExplorationAgent(session),
            })

            log.info("pipeline.route", mode="orchestrator", preview=first_message[:120])
            result = await orchestrator.run(first_message, context={
                "_history_turns": history_ctx["prior_turns"],
                "_history_summary": history_ctx["summary"],
                "_user_instruction": history_ctx["current_message"],
            })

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
