# Community 2

> 103 nodes

## Key Concepts

- **auth.py** (29 connections) — `backend/core/auth.py`
- **BaseModel** (23 connections)
- **AuthError** (23 connections) — `backend/core/auth.py`
- **users.py** (14 connections) — `backend/routes/users.py`
- **verify_token()** (7 connections) — `backend/core/auth.py`
- **bfts.py** (6 connections) — `backend/routes/bfts.py`
- **BftsLlmRequest** (6 connections) — `backend/schemas/bfts.py`
- **BftsLlmResponse** (6 connections) — `backend/schemas/bfts.py`
- **get_token()** (5 connections) — `frontend/cli/auth.py`
- **login()** (5 connections) — `backend/routes/auth.py`
- **status()** (4 connections) — `frontend/cli/auth.py`
- **ChatRequest** (4 connections) — `backend/schemas/chat.py`
- **coding.py** (4 connections) — `backend/services/agents/prompts/coding.py`
- **bfts_llm_proxy()** (4 connections) — `backend/routes/bfts.py`
- **decode_jwt()** (4 connections) — `backend/core/auth.py`
- **SupervisorDecision** (3 connections) — `backend/schemas/orchestrator.py`
- **chat.py** (3 connections) — `backend/routes/chat.py`
- **CodePlan** (3 connections) — `backend/schemas/coding.py`
- **ExperimentIteration** (3 connections) — `backend/schemas/coding.py`
- **ReviewDecision** (3 connections) — `backend/schemas/reviewer.py`
- **_call_openai()** (3 connections) — `backend/routes/bfts.py`
- **_call_anthropic()** (3 connections) — `backend/routes/bfts.py`
- **routes/bfts.py — LLM proxy endpoint for BFTS running on client side.  POST /bfts** (3 connections) — `backend/routes/bfts.py`
- **LLM proxy for BFTS. All BFTS work is code-related, so Claude is the     default.** (3 connections) — `backend/routes/bfts.py`
- **Call OpenAI for general BFTS tasks, with retry.** (3 connections) — `backend/routes/bfts.py`
- *... and 78 more nodes in this community*

## Relationships

- [[Community 4]] (4 shared connections)
- [[Community 1]] (4 shared connections)
- [[Community 10]] (2 shared connections)
- [[Community 6]] (2 shared connections)
- [[Community 0]] (1 shared connections)

## Source Files

- `backend/core/auth.py`
- `backend/routes/_deps.py`
- `backend/routes/auth.py`
- `backend/routes/bfts.py`
- `backend/routes/chat.py`
- `backend/routes/users.py`
- `backend/schemas/auth.py`
- `backend/schemas/bfts.py`
- `backend/schemas/chat.py`
- `backend/schemas/coding.py`
- `backend/schemas/orchestrator.py`
- `backend/schemas/reviewer.py`
- `backend/services/agents/coding.py`
- `backend/services/agents/prompts/coding.py`
- `frontend/cli/auth.py`

## Audit Trail

- EXTRACTED: 258 (83%)
- INFERRED: 53 (17%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*