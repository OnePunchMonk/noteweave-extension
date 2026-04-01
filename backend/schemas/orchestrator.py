from pydantic import BaseModel


class OrchestratorDecision(BaseModel):
    """Structured output from the orchestrator LLM call."""
    response: str               # message shown to the user
    ready_to_research: bool     # user explicitly confirmed they want to start
    summary: str                # conversation summary written when ready_to_research=True
