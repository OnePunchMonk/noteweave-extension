from typing import Literal
from pydantic import BaseModel


class SupervisorDecision(BaseModel):
    """Routing decision from the supervisor LLM."""
    response: str       # text to stream to user; empty string = say nothing, just route
    next_agent: Literal[
        "exploration",  # search literature, summarize PDFs, help form a research brief
        "wait",         # stay in conversation — supervisor needs more user input
        "end",          # pipeline is complete or user wants to stop
    ]
    reason: str         # brief internal reasoning (not shown to user)
