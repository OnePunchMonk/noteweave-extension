"""
agents/orchestrator.py — Orchestrator ReACT agent.

Routes between specialist agents based on pipeline state.
Handles the cycle: reviewer says "revise" → continuation engine → hypothesis again.
"""
from __future__ import annotations

import json

from core.logger import get_logger
from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import ORCHESTRATOR_STATIC
from services.agents.prompts.utils import ORCHESTRATOR_STATE_RECENCY_NOTE
from services.tools.common import chat_tool
from services.tools.routing import route_to_agent_tool

log = get_logger(__name__)


class OrchestratorAgent(ReACTAgent):
    name = "orchestrator"
    static_prompt = ORCHESTRATOR_STATIC
    # Pure router: no file I/O, no plan, no shell. The base class still
    # auto-registers read_url + memory + finish via __init__; we strip
    # those manually below to keep the orchestrator's tool surface as
    # narrow as possible (route + chat + finish).
    enable_bash = False
    enable_read_file = False
    enable_write_file = False
    enable_plan = False
    # `chat` is a one-shot reply (greetings, identity, Case G coding-handoff).
    # Without marking it terminal, the LLM kept emitting fresh greeting
    # variants on each iteration before remembering to call `finish` — see
    # the 3-greetings bug reproducer in worker-1.log around 2026-05-01T19:50.
    terminal_tools = frozenset({"finish", "chat"})
    # Routing is a 5k-token classification — full reasoning is wasted latency.
    # The chat-bar model picker applies one model to every agent; we strip
    # reasoning here so picking gpt-5/5.4/5.5 doesn't stall every turn on a
    # 30s reasoning preamble before the route_to_agent tool call. Ignored on
    # Claude (no equivalent knob).
    reasoning_effort = "minimal"

    def __init__(self, session) -> None:
        super().__init__(session)
        # Orchestrator only makes routing decisions — it never writes long
        # answers, never analyzes papers. We were using gpt-5-nano for
        # cost, but a real-session log review showed nano misroutes
        # follow-up turns: it ignores the user's latest message when it
        # also sees `papers: SET` in state, and reuses the prior turn's
        # framing. gpt-5-mini follows multi-turn context noticeably
        # better at ~10x cost, but orchestrator turns are tiny (under 5k
        # input tokens) so the bill is still negligible.
        # If the user already pinned an override (unusual but possible
        # via a future power-user surface), respect that.
        if not self.model_id:
            # Default = gpt-5-mini. But if the user is on BYOK with
            # ONLY their Anthropic key set, an OpenAI default would
            # immediately throw BYOKMissingKeyError. Fall back to a
            # cheap Claude model so routing still works — Haiku is
            # comparable quality for this 5k-token classification job.
            from core.byok_context import pick_infra_model
            self.model_id = pick_infra_model("gpt-5-mini", claude_default="claude-haiku-4-5")
            self.llm_provider = "anthropic" if self.model_id.lower().startswith("claude") else "openai"
        self._agent_registry: dict = {}

        # Strip everything ReACTAgent.__init__ auto-registered (read_url,
        # read_memory, write_memory, finish). The orchestrator is a pure
        # router — giving it side-effecting tools tempted the LLM to "just
        # do a quick read" mid-route, which both wasted iterations and
        # produced confusing UX (tool calls firing before the routed agent
        # even started). We re-register only `finish` from the universal
        # set, plus the routing + chat tools. Keep `_tools` instance-local
        # so we don't clobber other agents.
        self._tools = {}

        # route_to_agent needs custom execute (accesses agent registry)
        rt = route_to_agent_tool()
        rt.execute = self._route_to_agent
        self.register_tool(rt)

        # `chat` stays — for greetings, identity questions, and the
        # "instructions.md is ready, hand it to Claude Code" coding-handoff
        # reply. These don't justify a full route to exploration.
        self.register_tool(chat_tool(self.name))

        # `finish` ends the ReACT loop after routing/chatting completes.
        # Re-import here rather than rely on super().__init__ since we
        # just blew away its registrations.
        from services.tools.filesystem import finish_tool
        self.register_tool(finish_tool())

    def set_agents(self, agents: dict) -> None:
        self._agent_registry = agents

    async def _route_to_agent(self, session, agent: str, task: str = "") -> str:
        # Defensive fallback: if the LLM asks for an agent that doesn't exist
        # (happens when old prompts / stale tool schemas leak through),
        # route to exploration rather than returning an error string that
        # traps the LLM in a retry loop and leaves the client spinning.
        if agent not in self._agent_registry:
            fallback = "exploration"
            if fallback not in self._agent_registry:
                return f"Unknown agent: {agent}. Available: {list(self._agent_registry.keys())}"
            log.warning(
                "orchestrator.route.fallback",
                requested=agent,
                fallback=fallback,
            )
            agent = fallback

        # Server-side guardrail: gpt-5-mini routinely violates Case A
        # ("if scope_brief is empty MUST route to scoping") even with the
        # HARD RULE in the prompt — it just emits
        # route_to_agent("exploration", task="Execute the scope brief")
        # for a brief that doesn't exist. Empirically saw this several times
        # on fresh-ask sessions (see ext_1779090978833 @ 13:26:25).
        #
        # If the LLM picks exploration but scope_brief is empty AND the user
        # didn't paste a paper id/URL (Case A0), rewrite to scoping silently.
        if agent == "exploration" and "scoping" in self._agent_registry:
            scope_brief = session.state.get("scope_brief")
            has_scope = isinstance(scope_brief, dict) and bool(scope_brief.get("pill"))
            if not has_scope:
                user_msg = (session.state.get("_last_user_message") or "").strip()
                import re as _re
                # Case A0 signals — user named a specific paper to analyze.
                # Allow exploration to skip scoping in this narrow case.
                _PAPER_REF = _re.compile(
                    r"(arxiv\.org/(?:abs|pdf)/|"
                    r"\barxiv:?\s*\d{4}\.\d{4,5}|"
                    r"\bdoi:?\s*10\.\d{4,9}/|"
                    r"\b10\.\d{4,9}/[-._;()/:A-Z0-9a-z]+|"
                    r"\.pdf(\s|$|[?#])|"
                    r"\bpmid:?\s*\d{6,9}|"
                    r"\bpmc:?\s*PMC\d+)",
                    _re.IGNORECASE,
                )
                if not _PAPER_REF.search(user_msg):
                    log.warning(
                        "orchestrator.route.scope_gate_redirect",
                        requested=agent,
                        rewriting_to="scoping",
                        reason="scope_brief empty AND no paper-ref in user msg",
                        user_msg_preview=user_msg[:100],
                        orchestrator_task_preview=task[:100],
                    )
                    agent = "scoping"
                    # Scoping shouldn't see the orchestrator's
                    # "Execute the scope brief" template since no brief
                    # exists yet. Hand it a clean task derived from the
                    # user's literal message so the questionnaire is
                    # scoped to the actual research ask.
                    task = (
                        "Run the scoping questionnaire for the user's "
                        f"research request: {user_msg[:500]}"
                        if user_msg else
                        "Run the scoping questionnaire for the user's research request."
                    )

        specialist = self._agent_registry[agent]

        # Prepend the literal user message to the orchestrator's paraphrase.
        # Without this, specialists only see the routing LLM's reframing of
        # the user's intent, which loses recency and lets old session-state
        # (e.g. `papers: SET`) override the new ask. _last_user_message is
        # set in pipeline.run_pipeline before orchestrator.run().
        user_msg = (session.state.get("_last_user_message") or "").strip()

        # Pull any prior agent's handoff_brief written into session.state
        # by an earlier _route_to_agent call this same turn (scoping →
        # exploration is the canonical chain). This is the multi-agent
        # handoff pattern from Anthropic's research-agent blog: structured
        # result + purpose-written summary + disk artifact pointer. We
        # prepend it to the specialist's task so they don't have to read
        # session.state to know what the previous agent already did.
        prior_brief = (session.state.get("_last_handoff_brief") or "").strip()

        parts: list[str] = []
        if user_msg:
            parts.append(f"User said: {user_msg}")
        if prior_brief:
            parts.append(prior_brief)
        if task.strip():
            parts.append(f"Orchestrator routing note: {task}")

        specialist_task = "\n\n".join(parts) if parts else task

        # Forward the multi-turn context bundle attached to this orchestrator
        # so the specialist's loop can seed messages with prior turns too.
        forward_ctx = dict(session.state)
        forward_ctx["_history_turns"] = self._history_turns
        forward_ctx["_history_summary"] = self._history_summary
        forward_ctx["_user_instruction"] = user_msg or self._user_instruction

        result = await specialist.run(specialist_task, context=forward_ctx)

        # Stash this specialist's handoff_brief so the NEXT specialist routed
        # to in the same orchestrator turn picks it up. Cleared at the start
        # of each pipeline run (pipeline.py wipes _last_handoff_brief on the
        # first orchestrator.run of a turn).
        if getattr(result, "handoff_brief", "").strip():
            session.state["_last_handoff_brief"] = result.handoff_brief

        if result.error:
            return f"Agent {agent} failed: {result.error}"

        session.state.update(result.output)

        # Mirror of scope_gate_redirect (HARD RULE 1): after scoping
        # completes successfully and scope_brief is now SET, HARD RULE 2
        # says orchestrator MUST chain into exploration on the same turn.
        # The LLM violates this routinely (see ext_1779347116263 @ 12:44 —
        # orchestrator emitted final_answer instead of routing). Enforce
        # server-side: invoke exploration inline and merge the result.
        if (
            agent == "scoping"
            and "exploration" in self._agent_registry
            and isinstance(session.state.get("scope_brief"), dict)
            and session.state["scope_brief"].get("pill")
        ):
            log.info(
                "orchestrator.route.post_scoping_autochain",
                reason="scope_brief now SET; chaining into exploration",
                session_id=getattr(session, "session_id", "?"),
            )
            user_msg_after = (session.state.get("_last_user_message") or "").strip()
            exploration_task = (
                "Execute the scope brief. The user's original message was: "
                f"{user_msg_after[:500]}" if user_msg_after
                else "Execute the scope brief."
            )
            forward_ctx2 = dict(session.state)
            forward_ctx2["_history_turns"] = self._history_turns
            forward_ctx2["_history_summary"] = self._history_summary
            forward_ctx2["_user_instruction"] = (
                user_msg_after or self._user_instruction
            )
            prior_brief2 = (session.state.get("_last_handoff_brief") or "").strip()
            parts2: list[str] = []
            if user_msg_after:
                parts2.append(f"User said: {user_msg_after}")
            if prior_brief2:
                parts2.append(prior_brief2)
            parts2.append(f"Orchestrator routing note: {exploration_task}")
            specialist2_task = "\n\n".join(parts2)
            specialist2 = self._agent_registry["exploration"]
            result2 = await specialist2.run(specialist2_task, context=forward_ctx2)
            if getattr(result2, "handoff_brief", "").strip():
                session.state["_last_handoff_brief"] = result2.handoff_brief
            if result2.error:
                return (
                    f"Agent scoping completed. Output: {list(result.output.keys())}. "
                    f"Auto-chained exploration failed: {result2.error}"
                )
            session.state.update(result2.output)
            return (
                f"Agent scoping completed. Output: {list(result.output.keys())}. "
                f"Auto-chained into exploration. Output: {list(result2.output.keys())}"
            )

        return f"Agent {agent} completed. Output: {list(result.output.keys())}"

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        state = self.session.state

        # Build the state summary. For most keys we just say SET/empty —
        # but for `papers` / `found_papers` we include the actual paper
        # titles so the orchestrator can tell when the user's latest
        # message names a NEW paper vs one we already have. Without this,
        # gpt-5-* sees "papers: SET" and assumes any title-shaped user
        # message refers to those papers, even when it doesn't.
        #
        # Decision-relevant keys are ALWAYS emitted (SET or empty), even
        # when absent from state. The orchestrator prompt branches on
        # `scope_brief` to decide between routing to scoping vs exploration;
        # if scope_brief never appears in the list (because it was never
        # set), gpt-5-mini frequently misroutes straight to exploration.
        DECISION_KEYS = ("scope_brief", "papers", "found_papers", "analyses", "instructions_md")
        seen: set[str] = set()
        lines: list[str] = []
        for k, v in state.items():
            if k in ("paper_records", "review_raw"):
                continue  # skip verbose
            if k.startswith("_"):
                continue  # internal plumbing (e.g. _last_user_message)
            seen.add(k)
            if k in ("papers", "found_papers") and isinstance(v, list) and v:
                titles = []
                for p in v[:8]:  # cap at 8 titles to keep prompt tight
                    t = (p.get("title") or "").strip()
                    if t:
                        titles.append(f'"{t[:120]}"')
                if titles:
                    lines.append(f"- {k} ({len(v)} total): " + "; ".join(titles))
                else:
                    lines.append(f"- {k}: SET ({len(v)} items, no titles)")
            else:
                lines.append(f"- {k}: {'SET' if v else 'empty'}")
        # Force-emit any decision-relevant key that wasn't in state.
        for k in DECISION_KEYS:
            if k not in seen:
                lines.append(f"- {k}: empty")
        state_summary = "\n".join(lines)

        full_task = (
            f"User message: {task}\n\n"
            f"Current pipeline state:\n{state_summary}\n\n"
            f"{ORCHESTRATOR_STATE_RECENCY_NOTE}"
        )

        # Persist the prompt for debugging — without this, the LLM input
        # is invisible after the fact and we can't tell why the model
        # made a routing decision. Logged to events.jsonl + kept on
        # session state for the most recent 10 turns.
        try:
            preview = full_task if len(full_task) <= 1500 else (full_task[:1500] + "…[truncated]")
            log.info(
                "orchestrator.task_built",
                full_task_preview=preview,
                full_task_chars=len(full_task),
                state_keys=list(state.keys()),
            )
            history = self.session.state.get("orchestrator_task_history") or []
            history.append({"task": full_task, "task_chars": len(full_task)})
            self.session.state["orchestrator_task_history"] = history[-10:]
        except Exception:
            pass  # logging must never break the agent

        return await super().run(full_task, context)

    async def _save_stage_context(self, result: dict) -> None:
        """Write .noteweave/context_orchestrator.md — routing summary + pointers.

        Base impl dumps `result` which is usually just the last sub-agent's
        return value. Here we write a human-readable map of what ran, what
        each sub-agent produced, and where to look for details.
        """
        from datetime import datetime

        state = self.session.state
        scope = state.get("scope_brief") or {}
        brief = state.get("brief") or {}
        papers = state.get("papers") or state.get("found_papers") or []
        analyses = state.get("analyses") or {}
        instructions = state.get("instructions_md") or ""

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Orchestrator Routing Summary\n",
        ]

        lines.append("## Pipeline state")
        lines.append(f"- Scope finalized: {'yes' if scope.get('pill') else 'no'}"
                     + (f" (pill=`{scope.get('pill')}`)" if scope.get("pill") else ""))
        lines.append(f"- Research brief: {'yes' if brief.get('system_description') else 'no'}")
        lines.append(f"- Papers found: {len(papers)}")
        lines.append(f"- Papers analyzed: {len(analyses)}")
        lines.append(f"- Instructions generated: {'yes' if instructions else 'no'}")
        lines.append("")

        lines.append("## Per-stage artifacts (read these for details)")
        lines.append("- `.noteweave/context_scoping.md` — research question, pill, keywords")
        lines.append("- `.noteweave/context_exploration.md` — papers surveyed + plan preview")
        lines.append("- `.noteweave/deep-analysis.md` — cross-paper synthesis (the master deep analysis)")
        lines.append("- `.noteweave/papers/<slug>/analysis.md` — per-paper E3 critique")
        lines.append("- `.noteweave/instructions.md` — experimental plan (if generated)")
        lines.append("- `.noteweave/context_coding.md` — coding agent env + progress")
        lines.append("- `.noteweave/context_draft.md` — draft sections + compiled PDF path")
        lines.append("")

        if isinstance(result, dict) and result:
            lines.append("## Last routing outcome")
            lines.append(f"```json\n{json.dumps(result, indent=2, default=str)[:2000]}\n```")

        content = "\n".join(lines)
        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_orchestrator.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass
