from typing import List, Literal

from pydantic import BaseModel


class AgentAction(BaseModel):
    """Flat action model for the ideation agent.

    The LLM must set `action` to one of the available tool names.
    - SearchSemanticScholar: set `query`, leave idea fields empty.
    - FinalizeIdea: fill in all idea fields, leave `query` empty.
    """
    action: Literal["SearchSemanticScholar", "FinalizeIdea"]
    query: str = ""
    Name: str = ""
    Title: str = ""
    Short_Hypothesis: str = ""
    Related_Work: str = ""
    Abstract: str = ""
    Experiments: List[str] = []
    Risk_Factors_and_Limitations: List[str] = []


class IdeaOutput(BaseModel):
    Name: str
    Title: str
    Short_Hypothesis: str
    Related_Work: str
    Abstract: str
    Experiments: List[str]
    Risk_Factors_and_Limitations: List[str]
