"""
agents/scoping.py — Scoping ReACT agent.

Turns a vague user query into a concrete research brief. Uses a single
batched questionnaire (ask_user_batch) instead of one-at-a-time questions,
optionally reads docs the user referenced, then emits a structured brief
that exploration consumes verbatim.

Tools:
  - ask_user_batch  (shared, REPLACES ask_user — scoping never asks one
                     question at a time; it gathers everything in one form)
  - read_doc        (shared / pulls workspace context)
  - plan / plan_update (inherited via enable_plan)
  - finalize_scope  (emits the brief and terminates scoping)
  - finish          (inherited; called after finalize_scope)
"""
from __future__ import annotations

import json
import logging

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import SCOPING_STATIC
from services.agents.prompts.utils import scoping_handoff_brief
from services.tools.common import ask_user_batch_tool
from services.tools.scoping_tools import finalize_scope_tool, read_doc_tool

logger = logging.getLogger(__name__)


class ScopingAgent(ReACTAgent):
    name = "scoping"
    static_prompt = SCOPING_STATIC
    enable_bash = False
    enable_read_file = True     # list_files + read_file + grep_file for workspace exploration; read_doc is still the preferred shortcut
    enable_write_file = False
    enable_plan = True          # scoping may want a quick "things to clarify" checklist
    llm_provider = "openai"
    # Scoping is short (questionnaire → finalize_scope). Low reasoning is
    # enough for the model to pick coherent follow-up questions without
    # paying the medium/high reasoning tax. Ignored on Claude.
    reasoning_effort = "low"

    def __init__(self, session) -> None:
        super().__init__(session)
        # Scoping uses BATCH questioning only — no single ask_user. This keeps
        # the UX consistent (one questionnaire card up front instead of N
        # back-and-forth chat bubbles).
        self.register_tool(ask_user_batch_tool(self.name))
        self.register_tool(read_doc_tool(self.name))
        self.register_tool(finalize_scope_tool())

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # Short-circuit policy:
        # - In ORCHESTRATOR mode (auto), if the user's message looks like a
        #   continuation on the existing brief, the orchestrator already
        #   chose to call us; trust it and skip re-gathering. The orchestrator
        #   will then route to exploration with the existing brief.
        # - In DIRECT mode (user explicitly typed [DIRECT:scoping] ...), they
        #   are *asking* scoping to do something. Short-circuiting here meant
        #   silently returning with no chat output — the UI showed nothing
        #   and the user thought their message was eaten. Always re-run
        #   scoping in direct mode if the task looks substantive.
        existing = self.session.state.get("scope_brief")
        is_direct = bool((context or {}).get("direct"))
        task_stripped = (task or "").strip()
        # Trivial filler messages — fine to short-circuit (re-running scoping
        # for "ok"/"yes" would just redisplay the questionnaire).
        trivial = task_stripped.lower() in {
            "", "ok", "okay", "yes", "yeah", "go", "continue", "k", "sure",
        }
        if isinstance(existing, dict) and existing.get("pill") and (not is_direct or trivial):
            logger.info(
                "scoping.short_circuit existing_pill=%s direct=%s trivial=%s",
                existing.get("pill"), is_direct, trivial,
            )
            # Even when short-circuiting, send the user a chat reply so the
            # UI doesn't look like it ate the message.
            try:
                await self.session.send_stream(
                    self.name,
                    f"Using your existing scope. "
                    f"Reply if you want to refine it, or pick **Explore** "
                    f"from the agent menu to start the search.",
                )
            except Exception:
                pass
            return AgentResult(
                output={"scope_brief": existing},
                handoff_brief=scoping_handoff_brief(existing),
            )

        if is_direct and isinstance(existing, dict) and existing.get("pill"):
            logger.info(
                "scoping.rescope_direct existing_pill=%s new_task_chars=%d",
                existing.get("pill"), len(task_stripped),
            )

        result = await super().run(task, context)
        # Bubble the brief out so orchestrator can pass it to exploration.
        out = dict(result.output or {})
        scope_brief = self.session.state.get("scope_brief", {})
        out["scope_brief"] = scope_brief
        result.output = out
        # Purpose-written handoff for the next agent (orchestrator forwards
        # this to whichever specialist runs after scoping — usually
        # exploration). See prompts/utils.scoping_handoff_brief.
        if isinstance(scope_brief, dict) and scope_brief.get("pill"):
            result.handoff_brief = scoping_handoff_brief(scope_brief)

        # Direct mode = user invoked scoping from the agent picker. They drove
        # this manually, so they need a nudge to switch to exploration next.
        # In orchestrator/auto mode the orchestrator chains to exploration on
        # its own — no nudge needed.
        if is_direct and isinstance(scope_brief, dict) and scope_brief.get("pill") and not result.error:
            try:
                await self.session.send_stream(
                    self.name,
                    "\n\nScope is locked in. Pick **Explore** from the agent "
                    "menu in the input bar to start the search.",
                )
            except Exception:
                pass

        return result

    async def _save_stage_context(self, result: dict) -> None:
        """Write .noteweave/context_scoping.md with the finalized research brief.

        The base implementation dumps `result` (usually sparse — just a
        success flag), which left users looking at empty files. The real
        work lives in `session.state['scope_brief']`, so render that.
        """
        from datetime import datetime

        brief = self.session.state.get("scope_brief", {}) or {}

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Scoping Brief\n",
        ]

        if not brief.get("pill"):
            lines.append("_Scoping did not finalize a brief on this run._\n")
            lines.append("## Conversation outcome")
            lines.append(f"```json\n{json.dumps(result, indent=2, default=str)[:2000]}\n```")
        else:
            rq = brief.get("research_question", "").strip()
            if rq:
                lines.append("## Research question")
                lines.append(f"> {rq}\n")

            lines.append("## Search routing")
            lines.append(f"- **Pill (domain):** `{brief.get('pill')}`")
            kws = brief.get("keywords") or []
            if kws:
                lines.append(f"- **Keywords:** {', '.join(f'`{k}`' for k in kws)}")
            yf, yt = brief.get("year_from"), brief.get("year_to")
            if yf or yt:
                lines.append(f"- **Year range:** {yf or '…'}–{yt or '…'}")
            lines.append(f"- **Sort:** {brief.get('sort', 'relevance')}")
            lines.append(f"- **Depth:** {brief.get('depth', 'thorough')}")
            if brief.get("open_access_only"):
                lines.append("- **Open access only:** yes")
            if brief.get("persona_override"):
                lines.append(f"- **Persona override:** {brief['persona_override']}")
            lines.append("")

            refs = brief.get("referenced_docs") or []
            if refs:
                lines.append("## Referenced documents")
                for d in refs:
                    lines.append(f"- `{d}`")
                lines.append("")

            notes = (brief.get("notes") or "").strip()
            if notes:
                lines.append("## Notes for exploration")
                lines.append(notes)
                lines.append("")

            lines.append("## Raw brief (for exploration agent)")
            lines.append(f"```json\n{json.dumps(brief, indent=2, default=str)}\n```")

        content = "\n".join(lines)
        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_scoping.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass
