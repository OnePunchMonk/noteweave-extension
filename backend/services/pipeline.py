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


async def _emit_suggested_actions(session: Session) -> None:
    """Emit CTA buttons after the pipeline finishes a turn.

    Picks 1-3 next-step actions based on which pipeline-state keys are
    SET. The frontend renders these as inline pill-buttons; clicking
    submits the `command` as a new user message (use `[DIRECT:agent]`
    prefix to bypass the orchestrator's routing pass).

    State-to-CTA mapping:
      scope_brief SET + papers empty    → "Start Exploration"
      papers SET + analyses empty       → "Read top 3" / "Read top 5 deep"
      analyses SET + instructions empty → "Generate plan"
      instructions_md SET               → "Open instructions" / "Hand to Claude Code"
    """
    state = session.state
    scope_brief = state.get("scope_brief") or {}
    has_scope = isinstance(scope_brief, dict) and bool(scope_brief.get("pill"))
    has_papers = bool(state.get("papers") or state.get("found_papers"))
    has_analyses = bool(state.get("analyses"))
    has_instructions = bool(state.get("instructions_md"))

    actions: list[dict] = []
    if has_instructions:
        actions.append({
            "label": "Open instructions.md",
            "command": "[DIRECT:exploration] Open .noteweave/instructions.md and summarize the plan.",
            "hint": "View the master experimental plan",
        })
    elif has_analyses:
        actions.append({
            "label": "Generate plan",
            "command": "[DIRECT:exploration] Generate the master instructions.md from the existing analyses.",
            "hint": "Synthesize all analyses into one actionable plan",
        })
    elif has_papers:
        actions.append({
            "label": "Read top 3 papers",
            "command": "[DIRECT:exploration] Download and read the top 3 papers from found_papers, then run deep_analysis_batch on all of them.",
            "hint": "Skim the most relevant papers (balanced)",
        })
        actions.append({
            "label": "Deep analysis on top 5",
            "command": "[DIRECT:exploration] Download and read the top 5 papers from found_papers, then run deep_analysis_batch (E3) on all 5.",
            "hint": "Most thorough — full E3 critique per paper",
        })
    elif has_scope:
        actions.append({
            "label": "Start Exploration",
            "command": "[DIRECT:exploration] Execute the scope brief.",
            "hint": "Search papers using the brief we just finalized",
        })

    if not actions:
        return
    await session.send_suggested_actions("pipeline", actions)


def _build_history_context(session: Session, message: str) -> dict:
    """Return the context bundle agent loops consume to seed their messages.

    The shape is:
      - "current_message":  user's literal current message (unchanged, high priority)
      - "prior_turns":      list[{role, content}] of last KEEP_RECENT_TURNS turns
      - "summary":          compaction summary (may be "")
      - "original_problem": pinned user goal from the very first turn

    `compact_history` should have been awaited before this is called, so
    the summary and original_problem are already current.

    The agent loops (`_run_openai`, `_run_anthropic`) inject these into
    the `messages` list. Prior turns become real user/assistant pairs;
    summary + original_problem ride along as system notes prepended
    before the recent turns.
    """
    from utils.compaction import KEEP_RECENT_TURNS

    # Load a bit more than KEEP_RECENT_TURNS so we can correctly identify
    # and drop the current user message — but never seed prior_turns with
    # more than KEEP_RECENT_TURNS pairs (the rest is the summary's job).
    history = session.store.load_chat_history(max_turns=KEEP_RECENT_TURNS * 2 + 2)
    summary = (session.state.get("history_summary") or "").strip()
    original_problem = (session.state.get("original_problem") or "").strip()

    # Drop the current user message from the history tail — it's about to
    # be sent as the new turn, not as prior context.
    prior = history
    if history:
        last = history[-1]
        if last.get("role") == "user":
            last_content = (last.get("content") or "").strip()
            if last_content == message.strip():
                prior = history[:-1]

    # Cap at KEEP_RECENT_TURNS. Anything older is covered by `summary`.
    if len(prior) > KEEP_RECENT_TURNS:
        prior = prior[-KEEP_RECENT_TURNS:]

    # Truncate per-turn content. Recent turns keep more for grounding;
    # older kept turns get a harder cap.
    PER_TURN_CAP_RECENT = 1500
    PER_TURN_CAP_OLD = 600
    cleaned: list[dict] = []
    for i, turn in enumerate(prior):
        role = turn.get("role") or "user"
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        cap = PER_TURN_CAP_RECENT if i >= len(prior) - 2 else PER_TURN_CAP_OLD
        if len(content) > cap:
            content = content[:cap].rstrip() + "…"
        cleaned.append({"role": role, "content": content})

    return {
        "current_message": message,
        "prior_turns": cleaned,
        "summary": summary,
        "original_problem": original_problem,
    }


async def run_pipeline(session: Session, first_message: str) -> None:
    """Run the ReACT agent pipeline."""

    try:
        # Fire-and-forget compaction. The summary it produces lands in
        # session.state['history_summary'] and is read by the NEXT turn's
        # _build_history_context — paying the 5-10s LLM cost in the
        # background instead of blocking first-token latency on this turn.
        # The current turn uses whatever summary the previous turn left
        # behind (slightly stale, acceptable).
        try:
            from utils.compaction import compact_history, KEEP_RECENT_TURNS
            from utils.llm_utils import (
                effective_context_limit_for_model,
                GENERAL_MODEL,
                COMPACT_AT_FRACTION,
            )

            hist_for_count = session.store.load_chat_history(max_turns=100)
            turn_count = sum(1 for t in hist_for_count if t.get("role") == "user")
            will_compact = turn_count > KEEP_RECENT_TURNS
            ctx_limit = effective_context_limit_for_model(GENERAL_MODEL)

            if will_compact:
                try:
                    ramp = min(1.0, (turn_count / max(1, KEEP_RECENT_TURNS)) * COMPACT_AT_FRACTION)
                    await session.send_context_usage(
                        tokens_used=int(ramp * ctx_limit),
                        tokens_limit=ctx_limit,
                        compacting=True,
                    )
                except Exception:
                    pass

                async def _bg_compact():
                    try:
                        summary = await compact_history(session)
                        if summary:
                            estimate = max(2_000, len(summary) // 4 + 4_000)
                            try:
                                await session.send_context_usage(
                                    tokens_used=estimate,
                                    tokens_limit=ctx_limit,
                                    compacting=False,
                                )
                            except Exception:
                                pass
                    except Exception as e:
                        log.warning("pipeline.compact_bg_failed", error=str(e))

                asyncio.create_task(_bg_compact())
            else:
                # Still capture original_problem cheaply (no LLM call when
                # below threshold).
                try:
                    await compact_history(session)
                except Exception:
                    pass
        except Exception as compact_err:
            log.warning("pipeline.compact_failed", error=str(compact_err))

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
                "_original_problem": history_ctx["original_problem"],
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
                "_original_problem": history_ctx["original_problem"],
            })

        if result.error:
            # Log the real agent error for ops; show the user only the
            # safe canonical message (agent.error often contains LLM body
            # text or partial tool arguments — must not propagate).
            log.error("pipeline.agent_error", error=str(result.error)[:500])
            await session.send_error(SAFE_USER_ERROR_MESSAGE)
        else:
            # Emit CTA buttons based on the session state we ended in.
            # The user can click these to continue without typing a
            # follow-up like "now generate the plan".
            try:
                await _emit_suggested_actions(session)
            except Exception as e:
                log.warning("pipeline.suggested_actions_failed", error=str(e))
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
