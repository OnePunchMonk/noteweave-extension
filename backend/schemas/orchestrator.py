from typing import Literal
from pydantic import BaseModel


class SupervisorDecision(BaseModel):
    """Routing decision from the supervisor LLM."""
    response: str       # text to stream to user; empty string = say nothing, just route
    next_agent: Literal[
        "planner",      # gather/refine research requirements
        "hypothesis",   # search literature + form hypothesis
        "coding",       # run experiments
        "draft",        # write paper sections
        "reviewer",     # review + score the draft
        "wait",         # stay in conversation — supervisor needs more user input
        "end",          # pipeline is complete or user wants to stop
    ]
    reason: str         # brief internal reasoning (not shown to user)
