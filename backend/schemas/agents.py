from pydantic import BaseModel


class HypothesisRequest(BaseModel):
    topic: str
    use_extractor: bool = False


class CodingRequest(BaseModel):
    instructions_md: str
    context_files: list[dict] = []  # [{path, content}]


class DraftRequest(BaseModel):
    idea: dict
    experiment_results: dict = {}
    plots: list[str] = []


class ReviewRequest(BaseModel):
    draft: str
    idea: dict = {}
