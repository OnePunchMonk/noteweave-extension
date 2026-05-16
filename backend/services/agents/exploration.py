"""
agents/exploration.py — Exploration ReACT agent.

Merges the old planner + hypothesis agents into a single agent with granular tools:
  - ask_user / finalize_brief / search_datasets  (from existing tools)
  - search_papers / download_and_read / deep_analysis / write_instructions  (new)

The agent decides which tools to use based on the user's query:
  - Vague query → plan first (ask_user + finalize_brief)
  - "Find papers on X" → search_papers only
  - "Understand this paper" → download_and_read + deep_analysis
  - Full research task → plan → search → download → analyze → write_instructions
"""
from __future__ import annotations

import json
import logging

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import EXPLORATION_STATIC
from services.agents.prompts.utils import exploration_handoff_brief
from services.tools.common import ask_user_tool
from services.tools.datasets import search_datasets_tool
from services.tools.brief import finalize_brief_tool
from services.tools.exploration_tools import (
    search_papers_v2_tool,
    download_and_read_tool,
    deep_analysis_tool,
    deep_analysis_batch_tool,
    write_instructions_tool,
)

logger = logging.getLogger(__name__)


class ExplorationAgent(ReACTAgent):
    name = "exploration"
    static_prompt = EXPLORATION_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = True
    enable_plan = True  # exploration is multi-step (search → analyze → plan); the
                        # plan tool both gives users a live checklist and prevents
                        # the prior crash where plan-mode prompts a `plan(...)`
                        # function call that wasn't registered.
    llm_provider = "openai"
    # Exploration is the workhorse — search planning, paper synthesis,
    # instructions.md drafting. Medium reasoning is the sweet spot: deeper
    # than scoping's `low` so query expansion + cross-paper synthesis work
    # well, but capped below `high` so multi-iteration runs don't stall on
    # reasoning preambles. Ignored on Claude (no equivalent knob).
    reasoning_effort = "medium"

    # Intra-agent compaction: this agent tends to do 8-15 iterations across
    # search_papers / download_and_read / deep_analysis_batch / write_instructions,
    # each with its own observation. Most are capped per-tool already (see
    # `obs_chars` on each Tool), but if a deep_analysis review or a paper
    # body slips through, this is the backstop. Run every 6 iterations
    # instead of the default 10 — that's ~halfway through the typical run.
    compaction_interval = 6
    # Once compaction kicks in, hold per-observation length to ~2K chars
    # (matches the new default per-tool obs cap; keeps this from FIGHTING
    # the per-tool caps when both apply).
    compaction_obs_limit = 2000

    def __init__(self, session) -> None:
        super().__init__(session)
        # Existing tools (reused as-is)
        self.register_tool(ask_user_tool(self.name))
        self.register_tool(search_datasets_tool(self.name))
        self.register_tool(finalize_brief_tool())
        # New granular tools — paperclip-backed v2 (gxl.ai hybrid + Tavily
        # venue fallback). v1 fusion is intentionally unregistered.
        self.register_tool(search_papers_v2_tool(self.name))
        self.register_tool(download_and_read_tool(self.name))
        self.register_tool(deep_analysis_tool(self.name))
        self.register_tool(deep_analysis_batch_tool(self.name))
        self.register_tool(write_instructions_tool(self.name))

    async def _load_brief_from_context(self) -> dict:
        """Try to recover a brief from .noteweave/context_planner.md on the client."""
        try:
            await self.session.send_action(
                self.name, "read_file",
                {"path": ".noteweave/context_planner.md", "offset": 0, "limit": 8000},
            )
            content = await self.session.wait_observation("read_file", timeout=10)
            if content:
                import re
                match = re.search(r'```json\s*(\{.*?\})\s*```', content, re.DOTALL)
                if match:
                    return json.loads(match.group(1))
        except Exception as e:
            logger.debug("Could not load brief from context: %s", e)
        return {}

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # Only inject brief if it's already in session state (don't auto-read from disk)
        brief = self.session.state.get("brief", {})

        # Inject brief into task if available
        if brief.get("system_description"):
            task = (
                f"{task}\n\n"
                f"Existing ResearchBrief (already finalized):\n"
                f"```json\n{json.dumps(brief, indent=2, default=str)}\n```\n"
                f"You do NOT need to ask the user for requirements again. "
                f"Proceed with search, analysis, or instruction generation as appropriate."
            )

        # Scope brief from the scoping agent — drives pill, keywords, year
        # filters, depth, persona. Inject it prominently so the exploration
        # LLM doesn't waste a turn re-asking.
        scope = self.session.state.get("scope_brief") or {}
        if scope.get("pill"):
            # Mirror the pill into current_pill so search_papers picks it up
            # as the default without the LLM having to remember to pass it.
            self.session.state.setdefault("current_pill", scope.get("pill"))
            task = (
                f"{task}\n\n"
                f"Scope brief (from scoping agent — already finalized):\n"
                f"```json\n{json.dumps(scope, indent=2, default=str)}\n```\n"
                f"You have everything you need. Do NOT ask clarifying questions. "
                f"Steps:\n"
                f"1. Call search_papers with pill='{scope.get('pill')}', "
                f"your own query (synthesize from research_question + keywords), "
                f"and year_from/year_to if the brief specifies them.\n"
                f"2. Based on `depth`:\n"
                f"     - quick_scan → list papers, then finish.\n"
                f"     - thorough → download_and_read the top 2-3, then deep_analysis_batch on all of them in ONE call.\n"
                f"     - E3_on_top_papers → download_and_read top 5, then deep_analysis_batch on all 5 in ONE call.\n"
                f"3. Pass pill='{scope.get('pill')}' so the reviewer persona matches.\n"
                f"   Always prefer `deep_analysis_batch(titles=[...])` over multiple "
                f"`deep_analysis(title=...)` calls when you have 2+ papers — batch runs them in parallel.\n"
                f"4. Optionally call write_instructions to produce a plan.\n"
                f"\n"
                f"IMPORTANT — end-of-turn rules:\n"
                f"- After you present your final reply to the user (the paper list "
                f"or analysis summary), call `finish` IMMEDIATELY on the same turn. "
                f"Do not loop back through search_papers / deep_analysis again "
                f"unless the user explicitly asks for more.\n"
                f"- DO NOT call write_file for files under `.noteweave/` — the "
                f"backend writes context_exploration.md automatically after you "
                f"return. Calling write_file yourself duplicates the work and "
                f"duplicates the answer in the UI.\n"
                f"- Never restate the same paper list twice in one response.\n"
                f"\n"
                f"CRITICAL — match your reply to what you ACTUALLY did this turn "
                f"(depth='{scope.get('depth')}'):\n"
                f"- On `quick_scan`: you ONLY ran search_papers. There is no "
                f"  instructions.md. There are no per-paper analyses. There is "
                f"  no .noteweave/papers/<slug>/ subdir for this turn. Your "
                f"  reply must say so. DO NOT write a 'What's ready for you' "
                f"  block listing instructions.md or per-paper analyses on a "
                f"  quick_scan turn — those files do not exist. The right "
                f"  reply is a short paper list + an offer to dig deeper "
                f"  (\"want me to download and analyze the top 3?\").\n"
                f"- On `thorough` / `E3_on_top_papers`: only claim "
                f"  instructions.md exists if you called `write_instructions` "
                f"  this turn AND saw the success observation. Only claim "
                f"  per-paper analyses exist for papers that returned a "
                f"  successful `deep_analysis` (or `deep_analysis_batch`) "
                f"  observation. Do NOT pre-announce files that you only "
                f"  intend to write.\n"
                f"- If you need to mention a file path, first scan the "
                f"  `# Current Workspace` block in the system prompt — if the "
                f"  path is not listed there AND no tool call this turn just "
                f"  produced it, do not mention it.\n"
                f"\n"
                f"PAPER REFERENCES — always hyperlink, never show bare IDs:\n"
                f"- Every time you mention a paper in your reply (search "
                f"  results list, post-download summary, analysis recap), "
                f"  format it as a markdown link: `[Paper Title](URL)`.\n"
                f"- URL priority: arxiv (https://arxiv.org/abs/<id>) > "
                f"  doi (https://doi.org/<doi>) > the paper's url field. "
                f"  Use whichever is in the search result for that paper.\n"
                f"- NEVER write a bare arxiv id like `2406.07822` or "
                f"  `2412.16829` as the visible text — readers see digits, "
                f"  not a paper. If you only have an id and somehow no title "
                f"  (rare), at minimum render it as `[arxiv:2406.07822](https://arxiv.org/abs/2406.07822)`.\n"
                f"- For papers analyzed deeply this turn, the local analysis "
                f"  lives at `.noteweave/papers/<slug>/analysis.md` — feel "
                f"  free to add a parenthetical `(see .noteweave/papers/<slug>/analysis.md)` "
                f"  after the link so the user can jump to your critique."
            )

        # Inject existing state summary
        state_summary_parts = []
        found = self.session.state.get("found_papers", [])
        if found:
            state_summary_parts.append(f"Papers found so far: {len(found)}")
        texts = self.session.state.get("paper_texts", {})
        if texts:
            state_summary_parts.append(f"Papers read: {len(texts)} ({', '.join(texts.keys())})")
        analyses = self.session.state.get("analyses", {})
        if analyses:
            state_summary_parts.append(f"Papers analyzed: {len(analyses)}")
        if self.session.state.get("instructions_md"):
            state_summary_parts.append("Experimental plan: generated")

        if state_summary_parts:
            task += "\n\nCurrent session state:\n" + "\n".join(f"  - {s}" for s in state_summary_parts)

        # Inline the actual found_papers list when the task references it.
        # Without this, the model invents titles/arxiv IDs that look plausible
        # for the topic but aren't in our search results — `download_and_read`
        # then 404s or, worse, accepts a hallucinated arxiv_id like 2401.00001
        # and writes a stub.
        if found and ("found_papers" in task.lower() or "top " in task.lower()):
            top = found[:10]
            lines = ["\n\nfound_papers (exact list — pick titles/arxiv_ids ONLY from here):"]
            for i, fp in enumerate(top, 1):
                title = fp.get("title", "Untitled")
                ax = fp.get("arxiv_id") or ""
                doi = fp.get("doi") or ""
                ident = f" arxiv_id={ax}" if ax else (f" doi={doi}" if doi else "")
                lines.append(f"  {i}. {title}{ident}")
            lines.append(
                "Do NOT invent arxiv IDs or titles. If a paper isn't in this list, "
                "say so instead of guessing."
            )
            task += "\n".join(lines)

        result = await super().run(task, context)

        return AgentResult(
            output={
                "brief": self.session.state.get("brief", {}),
                "scope_brief": self.session.state.get("scope_brief", {}),
                "requirements": self.session.state.get("requirements", ""),
                "papers": self.session.state.get("papers", []),
                "paper_records": self.session.state.get("paper_records", []),
                "instructions_md": self.session.state.get("instructions_md", ""),
                "query_session_id": self.session.state.get("query_session_id", ""),
            },
            error=result.error,
            handoff_brief=exploration_handoff_brief(self.session.state),
        )

    async def _save_stage_context(self, result: dict) -> None:
        """Write context files (also writes planner/hypothesis context for future execution agent)."""
        from datetime import datetime

        brief = self.session.state.get("brief", {})
        papers = self.session.state.get("papers", [])
        found = self.session.state.get("found_papers", [])
        instructions = self.session.state.get("instructions_md", "")
        analyses = self.session.state.get("analyses", {})
        datasets = self.session.state.get("dataset_search_results", []) or []
        urls_read = self.session.state.get("urls_read", []) or []

        # --- Write .noteweave/context_exploration.md (combined) ---
        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Exploration Results\n",
        ]

        if brief.get("system_description"):
            lines.append("## Research Brief")
            lines.append(f"**System:** {brief.get('system_description', '')}")
            lines.append(f"**Metric:** {brief.get('primary_metric', '')} | "
                         f"Current: {brief.get('current_value', '')} | "
                         f"Target: {brief.get('target_value', '')}")
            lines.append(f"**Dataset:** {brief.get('dataset', '')}")
            lines.append("")

        if papers or found:
            paper_list = papers or found
            display_cap = 30
            shown = paper_list[:display_cap]
            total = len(paper_list)
            heading = (
                f"## Papers ({total} found, showing top {len(shown)})"
                if total > len(shown)
                else f"## Papers ({total})"
            )
            lines.append(heading)
            for i, p in enumerate(shown, 1):
                title = p.get("title", "Untitled")
                year = p.get("year", "?")
                lines.append(f"{i}. **{title}** ({year})")
                abstract = (p.get("abstract") or "").strip()
                if abstract:
                    # Full abstract, indented to render as the list item's
                    # continuation paragraph. No artificial truncation —
                    # an abstract is bounded (~250 words / 2000 chars), so
                    # the markdown file stays reasonable in size even with
                    # 30 papers.
                    lines.append(f"   {abstract}")
                lines.append("")

        if datasets:
            # `search_datasets` writes its hits to session.state["dataset_search_results"].
            # Surface them here so the context file shows the same datasets the
            # agent saw — was previously stored but never persisted to disk.
            lines.append(f"## Datasets considered ({len(datasets)})")
            for i, d in enumerate(datasets[:20], 1):
                source = d.get("source", "?")
                ds_id = d.get("id", "")
                title = (d.get("title") or "").strip()
                snippet = (d.get("snippet") or "").strip()
                lines.append(f"{i}. **[{source}]** `{ds_id}`")
                if title:
                    lines.append(f"   {title}")
                if snippet:
                    lines.append(f"   {snippet}")
                lines.append("")

        if urls_read:
            # Every read_url call records {url, source, total_chars, preview}
            # on session.state["urls_read"]. We persist the URL list + a thin
            # preview so the user can re-open them later; the full page
            # content stays only in the LLM tool-call history.
            lines.append(f"## URLs consulted ({len(urls_read)})")
            for i, u in enumerate(urls_read[-20:], 1):
                url = u.get("url", "")
                src = u.get("source", "?")
                size = u.get("total_chars", 0)
                preview = (u.get("preview") or "").replace("\n", " ").strip()
                lines.append(f"{i}. [{url}]({url}) — `{src}`, {size} chars")
                if preview:
                    lines.append(f"   {preview[:200]}…" if len(preview) > 200 else f"   {preview}")
                lines.append("")

        if analyses:
            lines.append(f"## Deep analyses ({len(analyses)} paper(s))")
            lines.append(
                "See [`.noteweave/deep-analysis.md`](deep-analysis.md) for the "
                "cross-paper synthesis with excerpts and links to each per-paper "
                "`papers/<slug>/analysis.md`.\n"
            )

        if instructions:
            lines.append("## Experimental Plan")
            lines.append(instructions)

        exploration_content = "\n".join(lines)
        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_exploration.md",
                "content": exploration_content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

        # --- Write .noteweave/context_planner.md (backward compat for coding agent) ---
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
                    label = key.replace("_", " ").title()
                    planner_lines.append(f"**{label}:** {val}")
            planner_lines.append(f"\n```json\n{json.dumps(brief, indent=2, default=str)}\n```")

            try:
                await self.session.send_action(self.name, "write_file", {
                    "path": ".noteweave/context_planner.md",
                    "content": "\n".join(planner_lines),
                })
                await self.session.wait_observation("write_file", timeout=10)
            except Exception:
                pass

        # --- Write .noteweave/context_hypothesis.md (backward compat for coding agent) ---
        if papers or instructions:
            hypo_lines = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Hypothesis Results\n",
                f"**Papers found:** {len(papers or found)}\n",
            ]
            if papers:
                hypo_lines.append("## Selected Papers")
                for i, p in enumerate(papers[:10], 1):
                    hypo_lines.append(f"{i}. **{p.get('title', '')}** ({p.get('year', '?')})")
                    hypo_lines.append("")
            if instructions:
                hypo_lines.append("## Experimental Plan\n")
                hypo_lines.append(instructions)

            try:
                await self.session.send_action(self.name, "write_file", {
                    "path": ".noteweave/context_hypothesis.md",
                    "content": "\n".join(hypo_lines),
                })
                await self.session.wait_observation("write_file", timeout=10)
            except Exception:
                pass

        # --- Write .noteweave/deep-analysis.md (synthesis across papers) ---
        # The user-facing "deep analysis" — a master synthesis that links
        # to every per-paper analysis.md and inlines excerpts so a skim
        # gives enough context without having to open N files. Was
        # `.noteweave/analysis.md` historically; renamed for clarity:
        # the per-paper file (analysis.md) is the raw E3 critique, the
        # parent file (deep-analysis.md) is the cross-paper synthesis.
        if analyses:
            from services.search.models import PaperRecord

            parent_lines = [
                f"<!-- Updated: {datetime.now().isoformat()} -->",
                "# Deep Analysis — Synthesis Across Papers\n",
                f"Generated by exploration agent. {len(analyses)} paper(s) deeply analyzed.\n",
            ]

            if brief.get("system_description"):
                parent_lines.append("## Research goal")
                parent_lines.append(f"> {brief.get('system_description', '')}\n")

            parent_lines.append("## Per-paper analyses (full files)")
            for title in analyses.keys():
                slug = PaperRecord.slug_from_title(title)
                parent_lines.append(f"- [{title}](papers/{slug}/analysis.md)")
            parent_lines.append("")

            parent_lines.append("## Per-paper analyses (full)")
            parent_lines.append(
                "_Each per-paper E3 critique inlined in full below. "
                "Also available individually under `papers/<slug>/analysis.md`._\n"
            )
            for title, review_text in analyses.items():
                slug = PaperRecord.slug_from_title(title)
                parent_lines.append(f"### {title}")
                parent_lines.append(f"**Source file:** [`.noteweave/papers/{slug}/analysis.md`](papers/{slug}/analysis.md)\n")
                parent_lines.append((review_text or "").strip())
                parent_lines.append("")

            if instructions:
                parent_lines.append("## Experimental plan")
                parent_lines.append(
                    "See [`.noteweave/instructions.md`](instructions.md) for the "
                    "full plan synthesized from these analyses.\n"
                )

            try:
                await self.session.send_action(self.name, "write_file", {
                    "path": ".noteweave/deep-analysis.md",
                    "content": "\n".join(parent_lines),
                })
                await self.session.wait_observation("write_file", timeout=10)
            except Exception:
                pass
