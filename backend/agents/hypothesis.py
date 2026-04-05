"""
agents/hypothesis.py — Hypothesis ReACT agent.

Uses resxiv's full Orchestrator.run(brief) — one call that does:
  search → rerank → select → download PDFs → E3 deep analysis → recommendation plan

Returns: QuerySession with papers, analyses, and experimental plan.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import HYPOTHESIS_STATIC

logger = logging.getLogger(__name__)


class HypothesisAgent(ReACTAgent):
    name = "hypothesis"
    max_iterations = 6
    static_prompt = HYPOTHESIS_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="run_e3_critic",
            description=(
                "Run E3 enhanced two-pass critic on a paper or text. "
                "Use this to deeply analyze a specific paper's content. "
                "Returns a 13-section structured review."
            ),
            parameters={
                "text": {"type": "string", "description": "Paper content to analyze"},
                "domain": {"type": "string", "description": "Research domain (auto, nlp, cv, rl)"},
                "title": {"type": "string", "description": "Paper title for display"},
            },
            execute=self._run_e3_critic,
        ))

        self.register_tool(Tool(
            name="run_full_pipeline",
            description=(
                "Run the full resxiv pipeline: search S2+arXiv → rerank (SPECTER2) → "
                "select papers → download PDFs → E3 deep analysis → trust ranking → "
                "experimental plan generation. Takes the ResearchBrief and returns everything."
            ),
            parameters={
                "brief_json": {"type": "string", "description": "ResearchBrief as JSON string"},
            },
            execute=self._run_full_pipeline,
        ))

    async def _run_e3_critic(self, session, text: str = "", domain: str = "auto", title: str = "") -> str:
        from agents.tools_e3 import run_e3_critic
        return await run_e3_critic(session, text=text, domain=domain, title=title)

    async def _run_full_pipeline(self, session, brief_json: str = "") -> str:
        """Run resxiv Orchestrator.run() — the full end-to-end pipeline."""
        from resxiv.search.orchestrator import Orchestrator
        from resxiv.search.models import ResearchBrief

        # Always prefer session state brief (from planner) — LLM often passes wrong fields
        brief_data = session.state.get("brief", {})
        if not brief_data and brief_json:
            try:
                brief_data = json.loads(brief_json)
            except (json.JSONDecodeError, ValueError):
                pass
        if not brief_data.get("system_description"):
            return "Error: No valid ResearchBrief found. Run the planner first."

        # Build ResearchBrief from stored data
        brief = ResearchBrief(
            system_description=brief_data.get("system_description", ""),
            primary_metric=brief_data.get("primary_metric", "performance"),
            current_value=float(brief_data.get("current_value", 0.0)),
            target_value=float(brief_data.get("target_value", 0.0)),
            dataset=brief_data.get("dataset", ""),
            tried_so_far=brief_data.get("tried_so_far", ""),
            prior_results=brief_data.get("prior_results", ""),
            hardware=brief_data.get("hardware", "1x GPU"),
            timeline_days=int(brief_data.get("timeline_days", 14)),
            failure_condition=brief_data.get("failure_condition", "No improvement"),
        )
        # Optional fields
        for field in ("current_method", "current_library", "domain", "falsifiable_question"):
            if brief_data.get(field):
                setattr(brief, field, brief_data[field])

        await session.send_stream(
            self.name,
            "Running full resxiv pipeline: search → rerank → select → download → "
            "deep analysis → recommendation...\nThis may take a few minutes.\n",
        )

        # Build config with S2 key and conservative rate limits
        from resxiv.search.config import (
            SearchConfig, RetrievalConfig, SourcesConfig,
        )
        from utils.llm_utils import _resolve_key

        cfg = SearchConfig()
        cfg.semantic_scholar_key = _resolve_key("s2_api_key", "S2_API_KEY")
        cfg.openai_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")
        # Conservative: fewer results per query to avoid S2 rate limits
        cfg.retrieval = RetrievalConfig(results_per_query=10, top_n_after_rerank=8)
        cfg.sources = SourcesConfig(semantic_scholar=True, arxiv=True)

        # Run orchestrator in thread pool (it's sync + blocking HTTP)
        loop = asyncio.get_event_loop()
        orchestrator = Orchestrator(cfg=cfg)

        try:
            query_session = await loop.run_in_executor(
                None, functools.partial(orchestrator.run, brief),
            )
        except Exception as exc:
            logger.exception("Resxiv orchestrator failed")
            return f"Pipeline failed: {type(exc).__name__}: {exc}"

        # Extract results
        num_candidates = len(query_session.all_candidates) if hasattr(query_session, 'all_candidates') else 0
        selected = query_session.selected_papers if hasattr(query_session, 'selected_papers') else []
        records = query_session.paper_records if hasattr(query_session, 'paper_records') else []

        analyzed = sum(1 for r in records if r.analysis_complete) if records else 0
        downloaded = sum(1 for r in records if r.pdf_downloaded) if records else 0

        # Load the recommendation/instructions markdown from disk
        instructions_md = ""
        try:
            from pathlib import Path
            sid = str(query_session.session_id)

            # Method 1: Check manifest for recommendation path
            results_dir = Path(orchestrator._cfg.output.results_dir).resolve()
            manifest_path = results_dir / f"session_{sid}.json"
            if manifest_path.exists():
                import json as _json
                manifest = _json.loads(manifest_path.read_text())
                rec_path = manifest.get("recommendation", {}).get("path")
                if rec_path and Path(rec_path).exists():
                    instructions_md = Path(rec_path).read_text(encoding="utf-8")
                    logger.info("Loaded recommendation plan from manifest: %s (%d chars)", rec_path, len(instructions_md))

            # Method 2: Scan recommendation output dir for session_id.md
            if not instructions_md:
                rec_cfg = getattr(orchestrator._cfg, 'recommendation', None)
                rec_output = getattr(rec_cfg, 'output_dir', None) if rec_cfg else None
                rec_dir = Path(rec_output or 'search_results').resolve()
                for pattern in [f"{sid}.md", f"*{sid}*.md"]:
                    for f in rec_dir.glob(pattern):
                        instructions_md = f.read_text(encoding="utf-8")
                        logger.info("Loaded recommendation plan from scan: %s (%d chars)", f, len(instructions_md))
                        break
                    if instructions_md:
                        break

            # Method 3: Find any recent .md in search_results/ as fallback
            if not instructions_md:
                for d in [results_dir, Path("search_results").resolve()]:
                    if d.is_dir():
                        md_files = sorted(d.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
                        if md_files:
                            instructions_md = md_files[0].read_text(encoding="utf-8")
                            logger.info("Loaded recommendation plan (fallback): %s (%d chars)", md_files[0], len(instructions_md))
                            break
        except Exception as e:
            logger.warning("Could not load recommendation plan: %s", e)

        session.state["instructions_md"] = instructions_md

        await session.send_stream(
            self.name,
            f"\nPipeline complete:\n"
            f"  Papers found: {num_candidates}\n"
            f"  Selected: {len(selected)}\n"
            f"  Downloaded: {downloaded}\n"
            f"  Analyzed (E3 critic): {analyzed}\n"
            f"  Instructions/plan: {'loaded' if instructions_md else 'not generated'}\n",
        )

        # Store in session state
        session.state["query_session_id"] = str(query_session.session_id) if hasattr(query_session, 'session_id') else ""
        session.state["papers"] = [
            {
                "title": getattr(p, 'title', ''),
                "year": getattr(p, 'year', None),
                "abstract": getattr(p, 'abstract', '')[:500],
                "authors": getattr(p, 'authors', [])[:3],
                "rerank_score": getattr(p, 'rerank_score', None),
            }
            for p in selected
        ]
        session.state["paper_records"] = [
            {
                "title": r.title,
                "slug": r.slug,
                "analysis_complete": r.analysis_complete,
                "analysis_summary": r.analysis_summary if hasattr(r, 'analysis_summary') else {},
            }
            for r in records
        ]

        # Build summary
        paper_list = "\n".join(
            f"  {i}. {p['title']} ({p.get('year', '?')})"
            for i, p in enumerate(session.state["papers"], 1)
        )
        return (
            f"Pipeline complete. {len(selected)} papers selected and analyzed.\n"
            f"Papers:\n{paper_list}\n"
            f"Session ID: {session.state['query_session_id']}\n"
            f"The experimental plan and analyses are stored on disk."
        )

    async def _save_stage_context(self, result: dict) -> None:
        """Save clean hypothesis context — papers found + plan summary."""
        from datetime import datetime
        papers = self.session.state.get("papers", [])
        session_id = self.session.state.get("query_session_id", "")

        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Hypothesis Results\n",
            f"**Session ID:** {session_id}",
            f"**Papers found:** {len(papers)}\n",
        ]

        if papers:
            lines.append("## Selected Papers")
            for i, p in enumerate(papers, 1):
                score = f" (relevance: {p.get('rerank_score', '?')})" if p.get('rerank_score') else ""
                lines.append(f"{i}. **{p.get('title', 'Untitled')}** ({p.get('year', '?')}){score}")
                abstract = p.get('abstract', '')
                if abstract:
                    lines.append(f"   {abstract[:200]}...")
                lines.append("")

        # Include instructions/plan if available
        instructions = self.session.state.get("instructions_md", "")
        if instructions:
            lines.append("\n## Experimental Plan (from recommender)\n")
            lines.append(instructions[:5000])
            if len(instructions) > 5000:
                lines.append(f"\n... (truncated, {len(instructions)} chars total)")

        content = "\n".join(lines)

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_hypothesis.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # Inject brief into task if available
        brief = self.session.state.get("brief", {})
        if brief:
            task = f"{task}\n\nResearchBrief (from planner):\n```json\n{json.dumps(brief, indent=2, default=str)}\n```"
            task += "\n\nThe brief is ready. Call run_full_pipeline immediately with this brief_json. Do NOT read files or ask questions."
        else:
            task = (
                f"{task}\n\n"
                "No ResearchBrief in session state. Use read_file to load .noteweave/context_planner.md "
                "(set limit=8000 to get the full file), extract the JSON brief from it, "
                "then call run_full_pipeline with that brief_json."
            )

        result = await super().run(task, context)
        return AgentResult(output={
            "papers": self.session.state.get("papers", []),
            "paper_records": self.session.state.get("paper_records", []),
            "query_session_id": self.session.state.get("query_session_id", ""),
        })
