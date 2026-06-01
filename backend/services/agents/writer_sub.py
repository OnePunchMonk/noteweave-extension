"""
agents/writer_sub.py — Writer Sub-agent.

Spawned by LeadExplorationAgent as the final phase after all analyses are done.
Isolated context window: only sees scope brief + analyses summary, not the full
download/search history. Calls write_instructions once and finishes.
"""
from __future__ import annotations

from services.agents.base import ReACTAgent, AgentResult
from services.agents.prompts.base import WRITER_SUB_STATIC
from services.tools.exploration_tools import write_instructions_tool


class WriterSubAgent(ReACTAgent):
    name = "writer_sub"
    static_prompt = WRITER_SUB_STATIC
    enable_bash = False
    enable_read_file = True    # may need to read an existing brief doc
    enable_write_file = True   # write_instructions calls write_file internally
    enable_plan = False
    llm_provider = "openai"
    reasoning_effort = "low"
    max_iterations = 4
    suppress_text_stream = True   # only LeadAgent's text reaches the user
    # Writer makes exactly 1 tool call (write_instructions). Window of 3
    # keeps task + tool call + result; obs cap avoids large plan previews
    # ballooning context before finish.
    compaction_interval = 2
    compaction_window = 3
    compaction_obs_limit = 500

    def __init__(self, session) -> None:
        super().__init__(session)
        self.register_tool(write_instructions_tool(self.name))

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        result = await super().run(task, context)
        return AgentResult(
            output={
                "instructions_md": self.session.state.get("instructions_md", ""),
                "query_session_id": self.session.state.get("query_session_id", ""),
            },
            error=result.error,
        )
