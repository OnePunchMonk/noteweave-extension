"""
agents/search_sub.py — Search Sub-agent.

Spawned by LeadExplorationAgent in parallel for each query cluster.
Isolated context window: only sees its own task + search tools.
Returns structured summary to LeadExplorationAgent via AgentResult.
"""
from __future__ import annotations

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import SEARCH_SUB_STATIC
from services.tools.exploration_tools import search_papers_v2_tool
from services.tools.datasets import search_datasets_tool


class SearchSubAgent(ReACTAgent):
    name = "search_sub"
    static_prompt = SEARCH_SUB_STATIC
    enable_bash = False
    enable_read_file = False
    enable_write_file = False
    enable_plan = False
    llm_provider = "openai"
    reasoning_effort = "low"
    max_iterations = 6
    suppress_text_stream = True   # only LeadAgent's text reaches the user
    # Search does 1-2 tool calls max. Compact every 3 iterations, keep only
    # last 4 messages (1 search result + current task). Obs cap tight —
    # search_papers_v2 obs_chars=7000 is already capped at the tool level.
    compaction_interval = 3
    compaction_window = 4
    compaction_obs_limit = 1000

    def __init__(self, session) -> None:
        super().__init__(session)
        # Only search tools — no file I/O, no download, no analysis
        self.register_tool(search_papers_v2_tool(self.name))
        self.register_tool(search_datasets_tool(self.name))

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        found = self.session.state.get("found_papers", [])
        return AgentResult(
            output={"found_papers": found},
            error=result.error,
        )
