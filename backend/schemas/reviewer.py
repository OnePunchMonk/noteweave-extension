from pydantic import BaseModel


class ReviewDecision(BaseModel):
    """Structured review output from the reviewer agent."""
    summary: str                    # 2-3 sentence paper summary
    strengths: list[str]            # what works well
    weaknesses: list[str]           # what needs improvement
    suggested_experiments: list[str]  # concrete next experiments to run
    overall_score: int              # 1-10
    recommendation: str             # "accept" | "revise" | "reject"
