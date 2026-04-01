from pydantic import BaseModel


class PlannerDecision(BaseModel):
    """Structured output from the planner LLM call."""
    response: str          # message shown to the user
    ready: bool            # true when enough context has been collected
    requirements: str      # concise research goal summary (filled when ready=True)
    use_extractor: bool    # whether the user wants deep PDF analysis of found papers
