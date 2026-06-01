"""
agents/analyze_sub.py — Analyze Sub-agent.

Spawned by LeadExplorationAgent for each batch of papers to download + analyze.
Isolated context window: only sees its task + download/analysis tools.
Full PDF text is stored in session.state["paper_texts"] and never enters
this agent's message history (obs_chars caps on download_and_read handle that).
"""
from __future__ import annotations

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import ANALYZE_SUB_STATIC
from services.tools.exploration_tools import (
    download_and_read_tool,
    deep_analysis_tool,
    deep_analysis_batch_tool,
)


class AnalyzeSubAgent(ReACTAgent):
    name = "analyze_sub"
    static_prompt = ANALYZE_SUB_STATIC
    enable_bash = False
    enable_read_file = False
    enable_write_file = True   # needs write_file to persist analysis.md artifacts
    enable_plan = False
    llm_provider = "openai"
    reasoning_effort = "medium"
    max_iterations = 8
    suppress_text_stream = True   # only LeadAgent's text reaches the user
    # Compact aggressively — each download_and_read + deep_analysis pair
    # adds a lot of history; trim early so context stays flat.
    compaction_interval = 4
    compaction_window = 8
    compaction_obs_limit = 1500

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(download_and_read_tool(self.name))
        self.register_tool(deep_analysis_tool(self.name))
        self.register_tool(deep_analysis_batch_tool(self.name))

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        analyses = self.session.state.get("analyses", {})
        return AgentResult(
            output={"analyses": analyses},
            error=result.error,
        )
