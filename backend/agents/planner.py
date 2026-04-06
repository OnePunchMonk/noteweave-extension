"""
agents/planner.py — Planner ReACT agent.

Gathers info from user, searches for datasets via Tavily, and builds
a resxiv ResearchBrief (10-point struct).
"""
from __future__ import annotations

import json
import logging
from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import PLANNER_STATIC

logger = logging.getLogger(__name__)


class PlannerAgent(ReACTAgent):
    name = "planner"
    max_iterations = 15
    static_prompt = PLANNER_STATIC
    enable_bash = False
    enable_read_file = True   # Can read workspace files for context
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question to gather info for the research brief.",
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question to ask the user"},
                },
                "required": ["question"],
            },
            execute=self._ask_user,
        ))

        self.register_tool(Tool(
            name="search_datasets",
            description=(
                "Search for datasets on HuggingFace and Kaggle using Tavily. "
                "Returns a list of matching datasets with source, id, title, snippet. "
                "After getting results, use ask_user to let the user pick one. "
                "Store the chosen dataset in the brief via finalize_brief."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (e.g. 'crowd counting NWPU')"},
                },
                "required": ["query"],
            },
            execute=self._search_datasets,
        ))

        self.register_tool(Tool(
            name="finalize_brief",
            description="Finalize the ResearchBrief when all info is gathered.",
            parameters={
                "type": "object",
                "properties": {
                    "system_description": {"type": "string", "description": "Description of the research system/task"},
                    "primary_metric": {"type": "string", "description": "Primary evaluation metric"},
                    "current_value": {"type": "number", "description": "Current metric value"},
                    "target_value": {"type": "number", "description": "Target metric value"},
                    "dataset": {"type": "string", "description": "Dataset name"},
                    "dataset_source": {"type": "string", "description": "huggingface or kaggle"},
                    "dataset_id": {"type": "string", "description": "e.g. owner/dataset-name"},
                    "tried_so_far": {"type": "string", "description": "What has been tried so far"},
                    "prior_results": {"type": "string", "description": "Prior experimental results"},
                    "hardware": {"type": "string", "description": "Available hardware"},
                    "timeline_days": {"type": "integer", "description": "Timeline in days"},
                    "failure_condition": {"type": "string", "description": "Condition that defines failure"},
                    "current_method": {"type": "string", "description": "Current method being used"},
                    "current_library": {"type": "string", "description": "Current library/framework"},
                    "domain": {"type": "string", "description": "Research domain"},
                },
                "required": ["system_description", "primary_metric", "current_value", "target_value", "dataset", "dataset_source", "dataset_id", "tried_so_far", "prior_results", "hardware", "timeline_days", "failure_condition", "current_method", "current_library", "domain"],
            },
            execute=self._finalize_brief,
        ))

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _search_datasets(self, session, query: str = "") -> str:
        """Search HuggingFace + Kaggle for datasets via Tavily."""
        import asyncio
        import functools

        if not query:
            return "Error: query is required"

        await session.send_stream(self.name, f"\nSearching for datasets: {query}...\n")

        from utils.dataset_utils import _tavily_search, _parse_dataset_results
        loop = asyncio.get_event_loop()
        fn = functools.partial(_tavily_search, f"machine learning dataset {query}", 8)
        raw = await loop.run_in_executor(None, fn)
        datasets = _parse_dataset_results(raw)

        if not datasets:
            return "No datasets found. Ask the user to specify a dataset manually."

        # Format results for the LLM
        lines = [f"Found {len(datasets)} datasets:\n"]
        for i, d in enumerate(datasets, 1):
            lines.append(f"  {i}. [{d['source']}] {d['id']}")
            if d.get('title'):
                lines.append(f"     {d['title'][:80]}")
            if d.get('snippet'):
                lines.append(f"     {d['snippet'][:120]}")
            lines.append("")

        # Store in session for reference
        session.state["dataset_search_results"] = datasets

        return "\n".join(lines) + "\nAsk the user which dataset to use (by number), or if they want to specify a custom one."

    async def _finalize_brief(self, session, **kwargs) -> str:
        from resxiv.search.models import ResearchBrief

        brief = ResearchBrief(
            system_description=kwargs.get("system_description", ""),
            primary_metric=kwargs.get("primary_metric", "performance"),
            current_value=float(kwargs.get("current_value", 0.0)),
            target_value=float(kwargs.get("target_value", 0.0)),
            dataset=kwargs.get("dataset", ""),
            tried_so_far=kwargs.get("tried_so_far", ""),
            prior_results=kwargs.get("prior_results", ""),
            hardware=kwargs.get("hardware", "1x GPU"),
            timeline_days=int(kwargs.get("timeline_days", 14)),
            failure_condition=kwargs.get("failure_condition", "No improvement over baseline"),
            current_method=kwargs.get("current_method", ""),
            current_library=kwargs.get("current_library", ""),
            domain=kwargs.get("domain", ""),
        )

        # Store in session state
        brief_dict = brief.__dict__ if hasattr(brief, '__dict__') else kwargs
        # Add dataset download info
        if kwargs.get("dataset_source") and kwargs.get("dataset_id"):
            brief_dict["dataset_source"] = kwargs["dataset_source"]
            brief_dict["dataset_id"] = kwargs["dataset_id"]

            # Generate bootstrap code for the coding agent
            from utils.dataset_utils import _download_huggingface, _download_kaggle
            if kwargs["dataset_source"] == "huggingface":
                brief_dict["dataset_bootstrap_code"] = _download_huggingface(kwargs["dataset_id"], "data")
            elif kwargs["dataset_source"] == "kaggle":
                brief_dict["dataset_bootstrap_code"] = _download_kaggle(kwargs["dataset_id"], "data")

        session.state["brief"] = brief_dict
        session.state["requirements"] = json.dumps(session.state["brief"], indent=2, default=str)

        return "ResearchBrief finalized."

    async def _save_stage_context(self, result: dict) -> None:
        """Save a clean, readable ResearchBrief — not raw JSON dump."""
        brief = self.session.state.get("brief", {})
        if not brief:
            return await super()._save_stage_context(result)

        from datetime import datetime
        lines = [
            f"<!-- Updated: {datetime.now().isoformat()} -->",
            "# Research Plan\n",
            f"**Topic:** {brief.get('system_description', '')}",
            f"**Domain:** {brief.get('domain', 'General')}",
            f"**Dataset:** {brief.get('dataset', 'TBD')} [{brief.get('dataset_source', '')}:{brief.get('dataset_id', '')}]" if brief.get('dataset_id') else f"**Dataset:** {brief.get('dataset', 'TBD')}",
            f"**Metric:** {brief.get('primary_metric', 'TBD')} (current: {brief.get('current_value', 0)}, target: {brief.get('target_value', 0)})",
            f"**Hardware:** {brief.get('hardware', '1x GPU')}",
            f"**Timeline:** {brief.get('timeline_days', 14)} days",
            f"**Prior work:** {brief.get('tried_so_far', 'none')}",
            f"**Prior results:** {brief.get('prior_results', 'none')}",
            f"**Failure condition:** {brief.get('failure_condition', 'No improvement')}",
            "",
            "## ResearchBrief (JSON)",
            "```json",
            json.dumps(brief, indent=2, default=str),
            "```",
        ]
        content = "\n".join(lines)

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_planner.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        return AgentResult(output={"brief": self.session.state.get("brief", {}),
                                    "requirements": self.session.state.get("requirements", "")})
