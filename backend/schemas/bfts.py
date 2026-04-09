from pydantic import BaseModel


class BftsLlmRequest(BaseModel):
    system: str | None = None
    user: str | None = None
    model: str = ""
    temperature: float = 0.7
    func_spec: dict | None = None
    max_tokens: int | None = None


class BftsLlmResponse(BaseModel):
    content: str
    model_used: str
