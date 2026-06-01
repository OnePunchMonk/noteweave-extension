"""
agents/lead.py — Lead Agent.

Single entry-point replacing Orchestrator + Scoping + monolithic Exploration.
Follows Claude's multi-agent research architecture:

  LeadAgent
    │
    │  1-3 LLM iterations max:
    │  • chat → finish (greetings, simple follow-ups)
    │  • ask_user_batch → finalize_scope → finish (vague queries)
    │  • finalize_scope → finish (specific queries, infer scope directly)
    │  • finish (direct paper ref — sub-agents handle automatically)
    │
    ├── [parallel] SearchSubAgent(query_A)   ← spawned after scope is set
    ├── [parallel] SearchSubAgent(query_B)
    ├── [parallel] SearchSubAgent(query_C)
    │
    ├── [parallel] AnalyzeSubAgent(papers_1)
    ├── [parallel] AnalyzeSubAgent(papers_2)
    │
    └── WriterSubAgent()  (when depth != quick_scan and analyses exist)

Context isolation:
  - Each sub-agent gets only the state keys it needs — no paper_texts
    leaking into search context, no search history in writer context.
  - LeadAgent's own context stays tiny (≤3 iterations, clarification only).
  - session.state is the shared memory layer between all agents.

Files written to workspace (.noteweave/...) are done by tool implementations
directly and are never summarised or lost.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import LEAD_AGENT_STATIC
from services.agents.prompts.utils import exploration_handoff_brief
from services.agents.search_sub import SearchSubAgent
from services.agents.analyze_sub import AnalyzeSubAgent
from services.agents.writer_sub import WriterSubAgent
from services.tools.common import ask_user_batch_tool, chat_tool
from services.tools.scoping_tools import finalize_scope_tool, read_doc_tool

logger = logging.getLogger(__name__)

_PAPER_REF = re.compile(
    r"(arxiv\.org/(?:abs|pdf)/|"
    r"\barxiv:?\s*\d{4}\.\d{4,5}|"
    r"\bdoi:?\s*10\.\d{4,9}/|"
    r"\b10\.\d{4,9}/[-._;()/:A-Z0-9a-z]+|"
    r"\.pdf(\s|$|[?#])|"
    r"\bpmid:?\s*\d{6,9}|"
    r"\bpmc:?\s*PMC\d+)",
    re.IGNORECASE,
)

_TRIVIAL = frozenset({
    "", "ok", "okay", "yes", "yeah", "go", "continue", "k", "sure",
    "hi", "hello", "hey", "thanks", "thank you", "great", "cool",
})

_ANALYZE_BATCH_SIZE = 3


def _clean_for_search(state: dict) -> dict:
    return {k: v for k, v in state.items() if k in (
        "scope_brief", "current_pill", "preferred_venue",
        "preferred_providers", "model_overrides",
        "_last_user_message", "_history_summary",
    )}


def _clean_for_analyze(state: dict) -> dict:
    return {k: v for k, v in state.items() if k in (
        "scope_brief", "current_pill", "found_papers",
        "paper_texts", "model_overrides",
        "_last_user_message", "_history_summary",
    )}


def _clean_for_writer(state: dict) -> dict:
    return {k: v for k, v in state.items() if k in (
        "scope_brief", "brief", "current_pill",
        "analyses", "found_papers", "paper_records", "model_overrides",
    )}


class LeadAgent(ReACTAgent):
    """
    Lead Agent — single entry point for all user messages.

    Does clarification inline (≤3 iterations), then fans out parallel
    sub-agents for search, analysis, and writing.
    """
    name = "lead"
    static_prompt = LEAD_AGENT_STATIC
    enable_bash = False
    enable_read_file = True    # read workspace files to understand user context before scoping
    enable_write_file = False  # sub-agents handle all workspace writes
    enable_plan = True         # plan tool registered when session mode == "plan"
    llm_provider = "openai"
    reasoning_effort = "minimal"
    max_iterations = 4         # clarification is max 2-3 turns; never more
    terminal_tools = frozenset({"finish", "chat"})

    def __init__(self, session) -> None:
        super().__init__(session)
        # Wipe everything auto-registered by base (read_url, memory, finish)
        # and rebuild with only what lead needs.
        self._tools = {}

        self.register_tool(ask_user_batch_tool(self.name))
        self.register_tool(finalize_scope_tool())
        self.register_tool(read_doc_tool(self.name))
        self.register_tool(chat_tool(self.name))

        from services.tools.filesystem import finish_tool
        self.register_tool(finish_tool())

        # Register plan/plan_update only in plan mode — keeps lead lightweight
        # in auto/ask mode while giving the checklist when the user wants it.
        if self.session.get_mode() == "plan":
            from services.tools.common import plan_tool, plan_update_tool
            self.register_tool(plan_tool(self.name))
            self.register_tool(plan_update_tool(self.name))

        # Model: default to gpt-5-mini (same as old orchestrator).
        # Fall back to Haiku on BYOK-Anthropic-only setups.
        if not self.model_id:
            from core.byok_context import pick_infra_model
            self.model_id = pick_infra_model(
                "gpt-5-mini", claude_default="claude-haiku-4-5"
            )
            self.llm_provider = (
                "anthropic"
                if self.model_id.lower().startswith("claude")
                else "openai"
            )

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        ctx = context or {}
        user_msg = (
            self.session.state.get("_last_user_message") or task or ""
        ).strip()
        is_trivial = user_msg.lower() in _TRIVIAL
        is_paper_ref = bool(_PAPER_REF.search(user_msg))
        has_scope = self._has_scope()

        # ── Trivial fast paths (no LLM needed) ───────────────────────────

        # Direct paper ref with no scope → analyze immediately
        if is_paper_ref and not has_scope:
            logger.info("lead.fast_path: paper_ref → spawn analyze")
            return await self._spawn_sub_agents(ctx, paper_ref=True)

        # Trivial affirmation + scope already set → continue sub-agents
        if is_trivial and has_scope:
            logger.info("lead.fast_path: trivial+scope → spawn sub-agents")
            return await self._spawn_sub_agents(ctx)

        # ── LLM turn: LeadAgent sees full work-done summary ──────────────
        # _build_task injects the structured work-done block so the LLM
        # knows exactly what exists and decides what to do next without
        # keyword guessing (write instructions, search more, chat, etc.)
        full_task = self._build_task(task)
        llm_result = await super().run(full_task, ctx)

        # After lead's LLM turn, check if scope is now set → fan out
        if self._has_scope():
            logger.info("lead.scope_set → spawning sub-agents")
            sub_result = await self._spawn_sub_agents(ctx)
            merged_output = dict(llm_result.output or {})
            merged_output.update(sub_result.output or {})
            return AgentResult(
                output=merged_output,
                error=sub_result.error or llm_result.error,
                handoff_brief=exploration_handoff_brief(self.session.state),
            )

        return AgentResult(
            output=llm_result.output or {},
            error=llm_result.error,
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Sub-agent fan-out
    # ─────────────────────────────────────────────────────────────────────────

    async def _spawn_sub_agents(
        self, context: dict, paper_ref: bool = False,
    ) -> AgentResult:
        scope = self.session.state.get("scope_brief") or {}
        depth = scope.get("depth", "thorough")

        if paper_ref:
            return await self._run_paper_ref(context)
        if depth == "quick_scan":
            return await self._run_quick_scan(context, scope)
        return await self._run_full(context, scope)

    async def _run_writer_only(self, context: dict) -> AgentResult:
        """Fast path: analyses already exist, just run writer_sub."""
        logger.info("lead.writer_only")
        self._ensure_brief_from_scope()
        writer = WriterSubAgent(self.session)
        fwd = _clean_for_writer(self.session.state)
        fwd["_history_turns"] = []
        fwd["_history_summary"] = ""
        r = await writer.run(
            "Generate the experimental plan from analyzed papers.",
            context=fwd,
        )
        if r.output:
            self.session.state.update(r.output)
        self._update_work_done()
        await self._save_stage_context()
        return AgentResult(
            output=self._collect_output(),
            error=r.error,
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    async def _run_quick_scan(self, context: dict, scope: dict) -> AgentResult:
        logger.info("lead.quick_scan")
        agent = SearchSubAgent(self.session)
        fwd = _clean_for_search(self.session.state)
        fwd["_history_turns"] = self._history_turns
        fwd["_history_summary"] = self._history_summary
        result = await agent.run(self._search_task(scope), context=fwd)
        if result.output:
            self.session.state.update(result.output)

        self._update_work_done()
        await self._emit_paper_list(self.session.state.get("found_papers", []))
        await self._save_stage_context()

        return AgentResult(
            output=self._collect_output(),
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    async def _run_paper_ref(self, context: dict) -> AgentResult:
        logger.info("lead.paper_ref → analyze_sub")
        user_msg = (self.session.state.get("_last_user_message") or "").strip()
        agent = AnalyzeSubAgent(self.session)
        fwd = _clean_for_analyze(self.session.state)
        fwd["_history_turns"] = self._history_turns
        fwd["_history_summary"] = self._history_summary
        result = await agent.run(
            f"Download and analyze the paper at: {user_msg}\n"
            "Use download_and_read first, then deep_analysis.",
            context=fwd,
        )
        if result.output:
            self.session.state.update(result.output)
        self._update_work_done()
        await self._save_stage_context()
        return AgentResult(
            output=self._collect_output(),
            error=result.error,
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    async def _run_full(self, context: dict, scope: dict) -> AgentResult:
        depth = scope.get("depth", "thorough")
        existing_found = self.session.state.get("found_papers") or []
        existing_analyses = self.session.state.get("analyses") or {}
        logger.info(
            "lead.full depth=%s existing_papers=%d existing_analyses=%d",
            depth, len(existing_found), len(existing_analyses),
        )

        # Phase 1 — parallel searches (skip if papers already found)
        if existing_found:
            logger.info("lead.full: skip search — %d papers already in state", len(existing_found))
            merged = list(existing_found)
        else:
            query_clusters = self._build_query_clusters(scope)
            search_coros = []
            for q in query_clusters:
                a = SearchSubAgent(self.session)
                fwd = _clean_for_search(self.session.state)
                fwd["_history_turns"] = self._history_turns
                fwd["_history_summary"] = self._history_summary
                search_coros.append(a.run(q, context=fwd))

            search_results = await asyncio.gather(*search_coros, return_exceptions=True)

            merged = []
            seen: set[str] = set()
            for r in search_results:
                if isinstance(r, Exception):
                    logger.warning("lead.search_sub error: %s", r)
                    continue
                for p in (r.output or {}).get("found_papers", []):
                    key = (p.get("arxiv_id") or p.get("doi") or p.get("title") or "").lower()
                    if key and key not in seen:
                        seen.add(key)
                        merged.append(p)
            self.session.state["found_papers"] = merged

        n_max = 5 if depth == "E3_on_top_papers" else 3
        to_analyze = [
            p.get("title", "") for p in merged[:n_max] if p.get("title")
        ]

        # Phase 2 — parallel analysis batches (skip if already analyzed)
        if existing_analyses:
            logger.info("lead.full: skip analyze — %d analyses already in state", len(existing_analyses))
        elif to_analyze:
            batches = [
                to_analyze[i:i + _ANALYZE_BATCH_SIZE]
                for i in range(0, len(to_analyze), _ANALYZE_BATCH_SIZE)
            ]
            analyze_coros = []
            for batch in batches:
                titles_str = "\n".join(f"- {t}" for t in batch)
                a = AnalyzeSubAgent(self.session)
                fwd = _clean_for_analyze(self.session.state)
                fwd["_history_turns"] = self._history_turns
                fwd["_history_summary"] = self._history_summary
                analyze_coros.append(a.run(
                    f"Download and analyze these papers:\n{titles_str}\n\n"
                    "Use deep_analysis_batch for all in one call after downloading.",
                    context=fwd,
                ))

            analyze_results = await asyncio.gather(
                *analyze_coros, return_exceptions=True
            )
            for r in analyze_results:
                if isinstance(r, Exception):
                    logger.warning("lead.analyze_sub error: %s", r)
                    continue
                if r.output:
                    existing = self.session.state.get("analyses", {})
                    existing.update(r.output.get("analyses") or {})
                    self.session.state["analyses"] = existing

        # Phase 3 — write instructions (skip if already written)
        analyses = self.session.state.get("analyses", {})
        scope_brief = self.session.state.get("scope_brief") or {}
        if self.session.state.get("instructions_md"):
            logger.info("lead.full: skip writer — instructions_md already exists")
        self._ensure_brief_from_scope()
        if analyses and scope_brief.get("pill") and not self.session.state.get("instructions_md"):
            writer = WriterSubAgent(self.session)
            fwd = _clean_for_writer(self.session.state)
            fwd["_history_turns"] = []
            fwd["_history_summary"] = ""
            r = await writer.run(
                "Generate the experimental plan from analyzed papers.",
                context=fwd,
            )
            if r.output:
                self.session.state.update(r.output)

        self._update_work_done()
        await self._emit_paper_list(self.session.state.get("found_papers", []))
        await self._save_stage_context()

        return AgentResult(
            output=self._collect_output(),
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────────────────────

    def _ensure_brief_from_scope(self) -> None:
        """Synthesize session.state['brief'] from scope_brief if missing.
        write_instructions needs brief.system_description; LeadAgent only
        sets scope_brief, so we derive it here before calling WriterSubAgent.
        """
        if self.session.state.get("brief", {}).get("system_description"):
            return
        scope_brief = self.session.state.get("scope_brief") or {}
        if not scope_brief.get("pill"):
            return
        rq = scope_brief.get("research_question", "") or f"Research on {scope_brief.get('pill', 'general')}"
        self.session.state["brief"] = {
            "system_description": rq,
            "primary_metric": "performance",
            "current_value": 0.0,
            "target_value": 0.0,
            "dataset": "",
            "tried_so_far": "",
            "prior_results": "",
            "hardware": "1x GPU",
            "timeline_days": 14,
            "failure_condition": "No improvement",
        }

    def _has_scope(self) -> bool:
        scope = self.session.state.get("scope_brief")
        return isinstance(scope, dict) and bool(scope.get("pill"))

    def _update_work_done(self) -> None:
        """Write a structured work-done summary into session.state after each phase.
        LeadAgent injects this into every LLM turn so the model knows exactly
        what has been done and can decide next steps without keyword guessing.
        """
        from services.search.models import PaperRecord
        state = self.session.state
        found = state.get("found_papers") or []
        analyses = state.get("analyses") or {}
        instructions = state.get("instructions_md") or ""
        scope = state.get("scope_brief") or {}

        analyses_paths = []
        for title in analyses:
            slug = PaperRecord.slug_from_title(title)
            analyses_paths.append(f".noteweave/papers/{slug}/analysis.md")

        # All paths below use the logical .noteweave/ prefix — session.py's
        # send_action rewrites them to .noteweave/sessions/<sid>/... automatically
        # for read_file/write_file/list_files calls, so the agent can use
        # these paths verbatim in tool calls and get the right session file.
        work_done = {
            "papers_found": len(found),
            "papers_found_path": ".noteweave/papers_found.md" if found else None,
            "papers_analyzed": list(analyses.keys()),
            "analyses_on_disk": analyses_paths,
            "deep_analysis_written": bool(analyses),
            "deep_analysis_path": ".noteweave/deep-analysis.md" if analyses else None,
            "instructions_written": bool(instructions),
            "instructions_path": ".noteweave/instructions.md" if instructions else None,
            "scope": {
                "pill": scope.get("pill"),
                "research_question": scope.get("research_question"),
                "depth": scope.get("depth"),
            } if scope.get("pill") else None,
        }
        state["_lead_work_done"] = work_done

    def _build_task(self, task: str) -> str:
        """Build the full task string injected into LeadAgent's LLM call.
        Includes a structured work-done block so the model sees exactly what
        sub-agents have produced and decides what to do next.
        """
        state = self.session.state
        work_done = state.get("_lead_work_done") or {}

        lines = ["## What has been done this session"]
        if not work_done:
            lines.append("- Nothing yet.")
        else:
            n_found = work_done.get("papers_found", 0)
            analyzed = work_done.get("papers_analyzed") or []
            if n_found:
                pfp = work_done.get("papers_found_path", "")
                lines.append(f"- Papers found: {n_found} — full list at `{pfp}`")
                lines.append(f"  (use read_file on `{pfp}` to check if a specific paper the user mentions is already there)")
            else:
                lines.append("- Papers found: none")
            if analyzed:
                lines.append(f"- Papers analyzed ({len(analyzed)}):")
                for t in analyzed:
                    lines.append(f"    • {t}")
                for p in (work_done.get("analyses_on_disk") or []):
                    lines.append(f"    → {p}")
                if work_done.get("deep_analysis_path"):
                    lines.append(f"  Cross-paper synthesis: {work_done['deep_analysis_path']}")
            else:
                lines.append("- Papers analyzed: none")
            if work_done.get("instructions_written"):
                lines.append(f"- Experimental plan: WRITTEN → {work_done['instructions_path']}")
            else:
                lines.append("- Experimental plan (instructions.md): NOT yet written")
            scope = work_done.get("scope") or {}
            if scope.get("research_question"):
                lines.append(f"- Research question: {scope['research_question']}")
            if scope.get("depth"):
                lines.append(f"- Depth: {scope['depth']}")

        lines.append("\n## User message")
        lines.append(task)
        return "\n".join(lines)

    def _search_task(self, scope: dict) -> str:
        rq = scope.get("research_question", "")
        pill = scope.get("pill", "")
        kws = ", ".join(scope.get("keywords") or [])
        yf = scope.get("year_from", "")
        yt = scope.get("year_to", "")
        parts = [f"Search for papers on: {rq}"]
        if pill:
            parts.append(f"pill={pill}")
        if kws:
            parts.append(f"keywords={kws}")
        if yf:
            parts.append(f"year_from={yf}")
        if yt:
            parts.append(f"year_to={yt}")
        return "\n".join(parts)

    def _build_query_clusters(self, scope: dict) -> list[str]:
        rq = scope.get("research_question", "")
        keywords = scope.get("keywords") or []
        depth = scope.get("depth", "thorough")

        def _t(query: str) -> str:
            parts = [f"Search for papers on: {query}"]
            if scope.get("pill"):
                parts.append(f"pill={scope['pill']}")
            if scope.get("year_from"):
                parts.append(f"year_from={scope['year_from']}")
            if scope.get("year_to"):
                parts.append(f"year_to={scope['year_to']}")
            return "\n".join(parts)

        clusters = [_t(rq)]
        if len(keywords) >= 2:
            clusters.append(_t(" ".join(keywords[:4])))
        if depth in ("thorough", "E3_on_top_papers") and len(clusters) < 3:
            clusters.append(_t(f"survey review {rq}"))
        return clusters

    def _collect_output(self) -> dict:
        s = self.session.state
        return {
            "brief": s.get("brief", {}),
            "scope_brief": s.get("scope_brief", {}),
            "requirements": s.get("requirements", ""),
            "papers": s.get("papers", []),
            "paper_records": s.get("paper_records", []),
            "instructions_md": s.get("instructions_md", ""),
            "query_session_id": s.get("query_session_id", ""),
        }

    async def _emit_paper_list(self, found: list) -> None:
        if not found:
            return
        # Show top 10 in chat with abstracts — full 40 are in papers_found.md
        shown = found[:10]
        lines = [f"\n**Found {len(found)} papers:**\n"]
        for i, p in enumerate(shown, 1):
            title = p.get("title", "Untitled")
            year = p.get("year", "")
            url = (
                f"https://arxiv.org/abs/{p['arxiv_id']}"
                if p.get("arxiv_id")
                else p.get("url", "")
            )
            entry = f"{i}. [{title}]({url})" if url else f"{i}. {title}"
            if year:
                entry += f" ({year})"
            lines.append(entry)
            # Include the abstract (already fetched) as indented context.
            # Cap at ~500 chars so 10 papers stay readable in chat; full
            # abstracts live in papers_found.md.
            abstract = (p.get("abstract") or "").strip()
            if abstract:
                if len(abstract) > 500:
                    abstract = abstract[:500].rstrip() + "…"
                lines.append(f"   {abstract}")
            lines.append("")
        await self.session.send_stream(self.name, "\n".join(lines) + "\n", history_exclude=True)

        # CTA button to open the full list — fires for any result count
        papers_found_path = ".noteweave/papers_found.md"
        label = (
            f"See all {len(found)} papers"
            if len(found) > 10
            else "Open papers list"
        )
        try:
            await self.session.send_suggested_actions("inline", [{
                "label": label,
                "path": papers_found_path,
                "hint": papers_found_path,
            }])
        except Exception:
            pass

    async def _save_stage_context(self, result: dict | None = None) -> None:
        """Write .noteweave/context_exploration.md and sibling files.
        Reuses the same logic as the old ExplorationAgent._save_stage_context.
        """
        from datetime import datetime
        from services.search.models import PaperRecord

        brief = self.session.state.get("brief", {})
        papers = self.session.state.get("papers", [])
        found = self.session.state.get("found_papers", [])
        instructions = self.session.state.get("instructions_md", "")
        analyses = self.session.state.get("analyses", {})

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Exploration Results\n",
        ]
        paper_list = papers or found
        if paper_list:
            shown = paper_list[:30]
            lines.append(
                f"## Papers ({len(paper_list)}" +
                (f", showing top {len(shown)})" if len(paper_list) > len(shown) else ")")
            )
            for i, p in enumerate(shown, 1):
                lines.append(f"{i}. **{p.get('title','Untitled')}** ({p.get('year','?')})")
                abstract = (p.get("abstract") or "").strip()
                if abstract:
                    lines.append(f"   {abstract}")
                lines.append("")

        if analyses:
            lines.append(f"## Deep analyses ({len(analyses)} paper(s))")
            lines.append(
                "See [`.noteweave/deep-analysis.md`](deep-analysis.md) for synthesis.\n"
            )
        if instructions:
            lines.append("## Experimental Plan")
            lines.append(instructions)

        async def _write(path: str, content: str) -> None:
            try:
                await self.session.send_action(self.name, "write_file", {
                    "path": path, "content": content,
                })
                await self.session.wait_observation("write_file", timeout=10)
            except Exception:
                pass

        await _write(".noteweave/context_exploration.md", "\n".join(lines))

        if brief.get("system_description"):
            planner = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Research Brief\n",
            ]
            for key in ("system_description", "primary_metric", "current_value",
                        "target_value", "dataset", "tried_so_far", "prior_results",
                        "hardware", "timeline_days", "failure_condition",
                        "current_method", "current_library", "domain"):
                val = brief.get(key, "")
                if val:
                    planner.append(f"**{key.replace('_',' ').title()}:** {val}")
            planner.append(
                f"\n```json\n{json.dumps(brief, indent=2, default=str)}\n```"
            )
            await _write(".noteweave/context_planner.md", "\n".join(planner))

        if analyses:
            parent = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Deep Analysis — Synthesis\n",
                f"{len(analyses)} paper(s) analyzed.\n",
            ]
            for title in analyses:
                slug = PaperRecord.slug_from_title(title)
                parent.append(f"- [{title}](papers/{slug}/analysis.md)")
            parent.append("")
            for title, review in analyses.items():
                slug = PaperRecord.slug_from_title(title)
                parent.append(f"### {title}")
                parent.append(
                    f"**Source:** [`.noteweave/papers/{slug}/analysis.md`]"
                    f"(papers/{slug}/analysis.md)\n"
                )
                parent.append((review or "").strip())
                parent.append("")
            await _write(".noteweave/deep-analysis.md", "\n".join(parent))
