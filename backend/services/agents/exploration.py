"""
agents/exploration.py — Lead Exploration Agent.

Replaces the old monolithic ExplorationAgent with a parallel sub-agent
orchestrator inspired by Anthropic's multi-agent research architecture:

  LeadExplorationAgent
    ├── [parallel] SearchSubAgent(query_A)
    ├── [parallel] SearchSubAgent(query_B)
    ├── [parallel] SearchSubAgent(query_C)
    │
    ├── [parallel] AnalyzeSubAgent(papers_batch_1)
    ├── [parallel] AnalyzeSubAgent(papers_batch_2)
    │
    └── WriterSubAgent()   (only when depth != quick_scan)

Each sub-agent gets:
  - An isolated, minimal context (only what it needs for its phase)
  - Only the tools for its phase (no 16-tool soup)
  - A fresh message history (no accumulated cross-phase context)

Session state is the shared memory layer:
  - found_papers   ← written by SearchSubAgents, read by Lead
  - paper_texts    ← written by AnalyzeSubAgents (via download_and_read)
  - analyses       ← written by AnalyzeSubAgents (via deep_analysis_batch)
  - instructions_md← written by WriterSubAgent

Files on disk (.noteweave/...) are written by tool implementations directly
and are never summarised or truncated — they live in the user's workspace.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import EXPLORATION_STATIC
from services.agents.prompts.utils import exploration_handoff_brief
from services.agents.search_sub import SearchSubAgent
from services.agents.analyze_sub import AnalyzeSubAgent
from services.agents.writer_sub import WriterSubAgent

logger = logging.getLogger(__name__)

# Paper reference regex — same as orchestrator's Case A0 check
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

# How many papers to send to each AnalyzeSubAgent batch
_ANALYZE_BATCH_SIZE = 3


def _clean_ctx_for_search(session_state: dict) -> dict:
    """Minimal context for SearchSubAgent — no paper_texts, no analyses."""
    return {
        k: v for k, v in session_state.items()
        if k in (
            "scope_brief", "current_pill", "preferred_venue",
            "preferred_providers", "model_overrides",
            "_last_user_message", "_history_summary",
        )
    }


def _clean_ctx_for_analyze(session_state: dict) -> dict:
    """Context for AnalyzeSubAgent — needs found_papers + paper_texts for lookup."""
    return {
        k: v for k, v in session_state.items()
        if k in (
            "scope_brief", "current_pill", "found_papers",
            "paper_texts", "model_overrides",
            "_last_user_message", "_history_summary",
        )
    }


def _clean_ctx_for_writer(session_state: dict) -> dict:
    """Context for WriterSubAgent — needs analyses + brief, NOT paper_texts."""
    return {
        k: v for k, v in session_state.items()
        if k in (
            "scope_brief", "brief", "current_pill",
            "analyses", "found_papers", "paper_records",
            "model_overrides", "_last_user_message",
        )
    }


class ExplorationAgent(ReACTAgent):
    """
    Lead Exploration Agent — orchestrates parallel sub-agents.

    Kept as 'ExplorationAgent' (not renamed) so pipeline.py, orchestrator.py,
    and the direct-agent registry require no changes beyond what pipeline.py
    already imports.
    """
    name = "exploration"
    static_prompt = EXPLORATION_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = True
    enable_plan = True
    llm_provider = "openai"
    reasoning_effort = "medium"
    # Lead agent does very few iterations (plan → confirm done)
    compaction_interval = 6
    compaction_window = 10
    compaction_obs_limit = 2000

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # ── Initialise base (loads history, state, etc.) ──────────────────
        # We call super().__init__ logic by running a no-op through the base
        # run to set up _history_turns / _history_summary / session context,
        # then drive sub-agents ourselves. Actually we just need to load
        # context into self — call _apply_context directly.
        self._apply_context(context or {})

        scope = self.session.state.get("scope_brief") or {}
        depth = scope.get("depth", "thorough")
        pill = scope.get("pill", "")
        keywords = scope.get("keywords") or []
        research_question = scope.get("research_question", "")
        year_from = scope.get("year_from")
        year_to = scope.get("year_to")

        # Mirror pill into current_pill for tool defaults
        if pill:
            self.session.state.setdefault("current_pill", pill)

        # ── Detect direct paper reference (Case A0) ───────────────────────
        user_msg = (self.session.state.get("_last_user_message") or task or "").strip()
        is_paper_ref = bool(_PAPER_REF.search(user_msg))

        # ── Quick-scan fast path ──────────────────────────────────────────
        if depth == "quick_scan" and not is_paper_ref:
            return await self._run_quick_scan(task, context, scope)

        # ── Full path: parallel search → parallel analyze → write ─────────
        return await self._run_full(task, context, scope, is_paper_ref)

    # ─────────────────────────────────────────────────────────────────────────
    # Quick-scan: single SearchSubAgent, no download, no analysis
    # ─────────────────────────────────────────────────────────────────────────

    async def _run_quick_scan(
        self, task: str, context: dict | None, scope: dict,
    ) -> AgentResult:
        logger.info("exploration.lead.quick_scan start")
        search_task = self._build_search_task(scope, task)
        agent = SearchSubAgent(self.session)
        fwd = _clean_ctx_for_search(self.session.state)
        fwd["_history_turns"] = self._history_turns
        fwd["_history_summary"] = self._history_summary
        result = await agent.run(search_task, context=fwd)
        if result.output:
            self.session.state.update(result.output)

        found = self.session.state.get("found_papers", [])
        await self._emit_paper_list(found)
        await self._save_stage_context({})

        return AgentResult(
            output=self._collect_output(),
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Full path: parallel searches → parallel analysis batches → writer
    # ─────────────────────────────────────────────────────────────────────────

    async def _run_full(
        self, task: str, context: dict | None, scope: dict, is_paper_ref: bool,
    ) -> AgentResult:
        depth = scope.get("depth", "thorough")
        logger.info("exploration.lead.full depth=%s paper_ref=%s", depth, is_paper_ref)

        # ── Phase 1: parallel searches ────────────────────────────────────
        if is_paper_ref:
            paper_titles_to_analyze = []
            user_msg = (self.session.state.get("_last_user_message") or "").strip()
        else:
            query_clusters = self._build_query_clusters(scope, task)
            search_tasks = []
            for q in query_clusters:
                a = SearchSubAgent(self.session)
                fwd = _clean_ctx_for_search(self.session.state)
                fwd["_history_turns"] = self._history_turns
                fwd["_history_summary"] = self._history_summary
                search_tasks.append(a.run(q, context=fwd))

            search_results = await asyncio.gather(*search_tasks, return_exceptions=True)

            # Merge found_papers from all search agents (dedup by arxiv_id/title)
            merged: list[dict] = list(self.session.state.get("found_papers", []))
            seen_keys: set[str] = {
                (p.get("arxiv_id") or p.get("doi") or p.get("title") or "").lower()
                for p in merged
            }
            for r in search_results:
                if isinstance(r, Exception):
                    logger.warning("exploration.search_sub failed: %s", r)
                    continue
                for p in (r.output or {}).get("found_papers", []):
                    key = (p.get("arxiv_id") or p.get("doi") or p.get("title") or "").lower()
                    if key and key not in seen_keys:
                        seen_keys.add(key)
                        merged.append(p)
            self.session.state["found_papers"] = merged

            n_max = 5 if depth == "E3_on_top_papers" else 3
            paper_titles_to_analyze = [
                p.get("title", "") for p in merged[:n_max] if p.get("title")
            ]

        # ── Phase 2: parallel analysis batches ───────────────────────────
        if paper_titles_to_analyze or is_paper_ref:
            if is_paper_ref:
                # Single direct paper — hand full task to one AnalyzeSubAgent
                user_msg = (self.session.state.get("_last_user_message") or "").strip()
                analyze_task = (
                    f"Download and analyze the paper at this reference: {user_msg}\n"
                    "Use download_and_read first, then deep_analysis."
                )
                a = AnalyzeSubAgent(self.session)
                fwd = _clean_ctx_for_analyze(self.session.state)
                fwd["_history_turns"] = self._history_turns
                fwd["_history_summary"] = self._history_summary
                r = await a.run(analyze_task, context=fwd)
                if r.output:
                    self.session.state.update(r.output)
            else:
                # Split papers into batches and run in parallel
                batches = [
                    paper_titles_to_analyze[i:i + _ANALYZE_BATCH_SIZE]
                    for i in range(0, len(paper_titles_to_analyze), _ANALYZE_BATCH_SIZE)
                ]
                analyze_coros = []
                for batch in batches:
                    titles_str = "\n".join(f"- {t}" for t in batch)
                    analyze_task = (
                        f"Download and analyze these papers:\n{titles_str}\n\n"
                        f"Use deep_analysis_batch for all papers in one call after downloading."
                    )
                    a = AnalyzeSubAgent(self.session)
                    fwd = _clean_ctx_for_analyze(self.session.state)
                    fwd["_history_turns"] = self._history_turns
                    fwd["_history_summary"] = self._history_summary
                    analyze_coros.append(a.run(analyze_task, context=fwd))

                analyze_results = await asyncio.gather(*analyze_coros, return_exceptions=True)
                for r in analyze_results:
                    if isinstance(r, Exception):
                        logger.warning("exploration.analyze_sub failed: %s", r)
                        continue
                    if r.output:
                        # Merge analyses dicts
                        new_analyses = r.output.get("analyses") or {}
                        existing = self.session.state.get("analyses", {})
                        existing.update(new_analyses)
                        self.session.state["analyses"] = existing

        # ── Phase 3: write instructions (if depth warrants it) ───────────
        analyses = self.session.state.get("analyses", {})
        scope_brief = self.session.state.get("scope_brief") or {}
        has_brief = bool(scope_brief.get("system_description") or scope_brief.get("pill"))

        if analyses and has_brief and not is_paper_ref:
            writer = WriterSubAgent(self.session)
            fwd = _clean_ctx_for_writer(self.session.state)
            fwd["_history_turns"] = []   # writer needs no history
            fwd["_history_summary"] = ""
            r = await writer.run(
                "Generate the experimental plan from the analyzed papers.",
                context=fwd,
            )
            if r.output:
                self.session.state.update(r.output)

        # ── Emit paper list + save context files ─────────────────────────
        found = self.session.state.get("found_papers", [])
        await self._emit_paper_list(found)
        await self._save_stage_context({})

        return AgentResult(
            output=self._collect_output(),
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────────────────────

    def _apply_context(self, context: dict) -> None:
        """Load context into self — mirrors what ReACTAgent.__init__ + run do."""
        self._history_turns = context.get("_history_turns") or []
        self._history_summary = context.get("_history_summary") or ""
        self._user_instruction = context.get("_user_instruction") or ""
        self._original_problem = context.get("_original_problem") or ""
        for k, v in context.items():
            if not k.startswith("_"):
                self.session.state.setdefault(k, v)

    def _build_search_task(self, scope: dict, task: str) -> str:
        pill = scope.get("pill", "")
        rq = scope.get("research_question", "")
        kws = ", ".join(scope.get("keywords") or [])
        year_from = scope.get("year_from", "")
        year_to = scope.get("year_to", "")
        parts = [f"Search for papers on: {rq or task}"]
        if pill:
            parts.append(f"pill={pill}")
        if kws:
            parts.append(f"keywords={kws}")
        if year_from:
            parts.append(f"year_from={year_from}")
        if year_to:
            parts.append(f"year_to={year_to}")
        return "\n".join(parts)

    def _build_query_clusters(self, scope: dict, task: str) -> list[str]:
        """Split scope into 1-3 search tasks for parallel sub-agents."""
        pill = scope.get("pill", "")
        rq = scope.get("research_question", "") or task
        keywords = scope.get("keywords") or []
        year_from = scope.get("year_from", "")
        year_to = scope.get("year_to", "")

        def _task(query: str) -> str:
            lines = [f"Search for papers on: {query}"]
            if pill:
                lines.append(f"pill={pill}")
            if year_from:
                lines.append(f"year_from={year_from}")
            if year_to:
                lines.append(f"year_to={year_to}")
            return "\n".join(lines)

        clusters = [_task(rq)]

        # Add keyword-driven cluster if we have enough keywords
        if len(keywords) >= 2:
            kw_query = " ".join(keywords[:4])
            clusters.append(_task(kw_query))

        # Add a broader/different-angle cluster for thorough searches
        depth = scope.get("depth", "thorough")
        if depth in ("thorough", "E3_on_top_papers") and rq and len(clusters) < 3:
            broader = f"survey review {rq}"
            clusters.append(_task(broader))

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
        lines = [f"\n**Found {len(found)} papers:**\n"]
        for i, p in enumerate(found[:10], 1):
            title = p.get("title", "Untitled")
            year = p.get("year", "")
            url = (
                f"https://arxiv.org/abs/{p['arxiv_id']}" if p.get("arxiv_id")
                else p.get("url", "")
            )
            if url:
                lines.append(f"{i}. [{title}]({url})" + (f" ({year})" if year else ""))
            else:
                lines.append(f"{i}. {title}" + (f" ({year})" if year else ""))
        if len(found) > 10:
            lines.append(f"\n_...and {len(found) - 10} more in `.noteweave/papers_found.md`_")
        await self.session.send_stream(self.name, "\n".join(lines) + "\n")

    async def _save_stage_context(self, result: dict) -> None:
        """Write .noteweave/context_exploration.md and sibling files."""
        from datetime import datetime
        from services.search.models import PaperRecord

        brief = self.session.state.get("brief", {})
        papers = self.session.state.get("papers", [])
        found = self.session.state.get("found_papers", [])
        instructions = self.session.state.get("instructions_md", "")
        analyses = self.session.state.get("analyses", {})
        datasets = self.session.state.get("dataset_search_results", []) or []
        urls_read = self.session.state.get("urls_read", []) or []

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Exploration Results\n",
        ]

        if papers or found:
            paper_list = papers or found
            shown = paper_list[:30]
            heading = (
                f"## Papers ({len(paper_list)} found, showing top {len(shown)})"
                if len(paper_list) > len(shown)
                else f"## Papers ({len(paper_list)})"
            )
            lines.append(heading)
            for i, p in enumerate(shown, 1):
                lines.append(f"{i}. **{p.get('title', 'Untitled')}** ({p.get('year', '?')})")
                abstract = (p.get("abstract") or "").strip()
                if abstract:
                    lines.append(f"   {abstract}")
                lines.append("")

        if datasets:
            lines.append(f"## Datasets ({len(datasets)})")
            for i, d in enumerate(datasets[:20], 1):
                lines.append(f"{i}. **[{d.get('source','?')}]** `{d.get('id','')}`")
                if d.get("title"):
                    lines.append(f"   {d['title']}")
                lines.append("")

        if urls_read:
            lines.append(f"## URLs consulted ({len(urls_read)})")
            for i, u in enumerate(urls_read[-20:], 1):
                url = u.get("url", "")
                lines.append(f"{i}. [{url}]({url}) — `{u.get('source','?')}`, {u.get('total_chars',0)} chars")
                lines.append("")

        if analyses:
            lines.append(f"## Deep analyses ({len(analyses)} paper(s))")
            lines.append(
                "See [`.noteweave/deep-analysis.md`](deep-analysis.md) for the "
                "cross-paper synthesis.\n"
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

        # Backward-compat files for coding agent
        if brief.get("system_description"):
            planner_lines = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Research Brief\n",
            ]
            for key in ("system_description", "primary_metric", "current_value",
                        "target_value", "dataset", "tried_so_far", "prior_results",
                        "hardware", "timeline_days", "failure_condition",
                        "current_method", "current_library", "domain"):
                val = brief.get(key, "")
                if val:
                    planner_lines.append(f"**{key.replace('_',' ').title()}:** {val}")
            planner_lines.append(f"\n```json\n{json.dumps(brief, indent=2, default=str)}\n```")
            await _write(".noteweave/context_planner.md", "\n".join(planner_lines))

        if papers or instructions:
            hypo_lines = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Hypothesis Results\n",
                f"**Papers found:** {len(papers or found)}\n",
            ]
            if papers:
                hypo_lines.append("## Selected Papers")
                for i, p in enumerate(papers[:10], 1):
                    hypo_lines.append(f"{i}. **{p.get('title','')}** ({p.get('year','?')})")
                    hypo_lines.append("")
            if instructions:
                hypo_lines.append("## Experimental Plan\n")
                hypo_lines.append(instructions)
            await _write(".noteweave/context_hypothesis.md", "\n".join(hypo_lines))

        if analyses:
            parent_lines = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Deep Analysis — Synthesis Across Papers\n",
                f"{len(analyses)} paper(s) deeply analyzed.\n",
            ]
            if brief.get("system_description"):
                parent_lines.append("## Research goal")
                parent_lines.append(f"> {brief.get('system_description','')}\n")
            parent_lines.append("## Per-paper analyses (full files)")
            for title in analyses.keys():
                slug = PaperRecord.slug_from_title(title)
                parent_lines.append(f"- [{title}](papers/{slug}/analysis.md)")
            parent_lines.append("")
            parent_lines.append("## Per-paper analyses (full)")
            for title, review_text in analyses.items():
                slug = PaperRecord.slug_from_title(title)
                parent_lines.append(f"### {title}")
                parent_lines.append(
                    f"**Source:** [`.noteweave/papers/{slug}/analysis.md`](papers/{slug}/analysis.md)\n"
                )
                parent_lines.append((review_text or "").strip())
                parent_lines.append("")
            if instructions:
                parent_lines.append("## Experimental plan")
                parent_lines.append(
                    "See [`.noteweave/instructions.md`](instructions.md) for the full plan.\n"
                )
            await _write(".noteweave/deep-analysis.md", "\n".join(parent_lines))
