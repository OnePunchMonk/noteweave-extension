"""
agents/hypothesis.py — Hypothesis ReACT agent.

Uses the full search pipeline: search → rerank → select → download → E3 deep analysis → recommendation.
"""
from __future__ import annotations

import json
import logging
import re

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import HYPOTHESIS_STATIC
from services.tools.analysis import e3_critic_tool
from services.tools.search import search_papers_tool

logger = logging.getLogger(__name__)

_GENERIC_DIRECT_TASKS = {
    "continue",
    "carry on",
    "go",
    "run",
    "run it",
    "continue hypothesis",
    "resume",
    "retry",
}


def _tokenize_topic(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if len(token) >= 4
    }


def _looks_like_new_topic(task: str) -> bool:
    normalized = " ".join(task.lower().split())
    if not normalized or normalized in _GENERIC_DIRECT_TASKS:
        return False
    return len(_tokenize_topic(task)) > 0


def _task_conflicts_with_brief(task: str, brief: dict) -> bool:
    if not _looks_like_new_topic(task):
        return False

    brief_text = " ".join(
        str(brief.get(field, ""))
        for field in ("system_description", "domain", "dataset", "current_method")
    )
    if not brief_text.strip():
        return False

    task_tokens = _tokenize_topic(task)
    brief_tokens = _tokenize_topic(brief_text)
    if not task_tokens or not brief_tokens:
        return False

    return task_tokens.isdisjoint(brief_tokens)


class HypothesisAgent(ReACTAgent):
    name = "hypothesis"
    max_iterations = 6
    static_prompt = HYPOTHESIS_STATIC
    enable_bash = False
    enable_read_file = True
    enable_write_file = False

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(e3_critic_tool())
        self.register_tool(search_papers_tool())

    async def _save_stage_context(self, result: dict) -> None:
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

        instructions = self.session.state.get("instructions_md", "")
        if instructions:
            lines.append("\n## Experimental Plan (from recommender)\n")
            lines.append(instructions[:5000])
            if len(instructions) > 5000:
                lines.append(f"\n... (truncated, {len(instructions)} chars total)")

        content = "\n".join(lines)
        try:
            await self.session.send_action(self.name, "write_file", {"path": ".noteweave/context_hypothesis.md", "content": content})
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def _load_brief_from_context(self) -> dict:
        try:
            await self.session.send_action(self.name, "read_file", {"path": ".noteweave/context_planner.md", "offset": 0, "limit": 8000})
            content = await self.session.wait_observation("read_file", timeout=10)
            if content:
                import re
                match = re.search(r'```json\s*(\{.*?\})\s*```', content, re.DOTALL)
                if match:
                    return json.loads(match.group(1))
        except Exception as e:
            logger.warning("Could not load brief from context: %s", e)
        return {}

    def _direct_run_error(self, task: str, brief: dict) -> str | None:
        if not brief.get("system_description"):
            return (
                "Hypothesis agent requires a planner-generated ResearchBrief. "
                "Run `planner` first or start a new session before using direct hypothesis."
            )

        if _task_conflicts_with_brief(task, brief):
            return (
                "Hypothesis agent already has a different ResearchBrief in this session. "
                "Start a new session or rerun `planner` for this topic before using direct hypothesis."
            )

        return None

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        is_direct = bool((context or {}).get("direct"))
        brief = self.session.state.get("brief", {})
        if not brief.get("system_description"):
            brief = await self._load_brief_from_context()
            if brief.get("system_description"):
                self.session.state["brief"] = brief

        if is_direct:
            guard_error = self._direct_run_error(task, brief)
            if guard_error:
                return AgentResult(error=guard_error)

        if brief.get("system_description"):
            task = f"{task}\n\nResearchBrief (from planner):\n```json\n{json.dumps(brief, indent=2, default=str)}\n```"
            task += "\n\nThe brief is ready. Call run_full_pipeline immediately."
        else:
            task += "\n\nNo ResearchBrief found. Ask the user to run the planner first."

        result = await super().run(task, context)
        return AgentResult(output={
            "papers": self.session.state.get("papers", []),
            "paper_records": self.session.state.get("paper_records", []),
            "query_session_id": self.session.state.get("query_session_id", ""),
        })
