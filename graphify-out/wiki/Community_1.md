# Community 1

> 114 nodes · cohesion 0.03

## Key Concepts

- **auth.py** (29 connections) — `backend/core/auth.py`
- **AuthError** (22 connections) — `backend/core/auth.py`
- **BaseModel** (22 connections)
- **users.py** (17 connections) — `backend/routes/users.py`
- **verify_token()** (7 connections) — `backend/core/auth.py`
- **bfts.py** (6 connections) — `backend/routes/bfts.py`
- **BftsLlmRequest** (6 connections) — `backend/schemas/bfts.py`
- **BftsLlmResponse** (6 connections) — `backend/schemas/bfts.py`
- **get_token()** (5 connections) — `frontend/cli/noteweave_cli/auth.py`
- **login()** (5 connections) — `backend/routes/auth.py`
- **decode_jwt()** (4 connections) — `backend/core/auth.py`
- **status()** (4 connections) — `frontend/cli/noteweave_cli/auth.py`
- **bfts_llm_proxy()** (4 connections) — `backend/routes/bfts.py`
- **ChatRequest** (4 connections) — `backend/schemas/chat.py`
- **coding.py** (4 connections) — `backend/services/agents/prompts/coding.py`
- **google_exchange_code()** (3 connections) — `backend/core/auth.py`
- **GoogleAuthRequest** (3 connections) — `backend/routes/auth.py`
- **LoginRequest** (3 connections) — `backend/routes/auth.py`
- **Register with email + password. Sends a 6-digit verification code.** (3 connections) — `backend/routes/auth.py`
- **ResendCodeRequest** (3 connections) — `backend/routes/auth.py`
- **send_verification_email()** (3 connections) — `backend/core/auth.py`
- **SignupRequest** (3 connections) — `backend/routes/auth.py`
- **VerifyEmailRequest** (3 connections) — `backend/routes/auth.py`
- **_call_anthropic()** (3 connections) — `backend/routes/bfts.py`
- **_call_openai()** (3 connections) — `backend/routes/bfts.py`
- *... and 89 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/core/auth.py`
- `backend/routes/_deps.py`
- `backend/routes/auth.py`
- `backend/routes/bfts.py`
- `backend/routes/chat.py`
- `backend/routes/users.py`
- `backend/routes/websocket.py`
- `backend/schemas/auth.py`
- `backend/schemas/bfts.py`
- `backend/schemas/chat.py`
- `backend/schemas/coding.py`
- `backend/schemas/orchestrator.py`
- `backend/schemas/reviewer.py`
- `backend/services/agents/coding.py`
- `backend/services/agents/prompts/coding.py`
- `backend/services/agents/prompts/reviewer.py`
- `frontend/cli/noteweave_cli/auth.py`

## Audit Trail

- EXTRACTED: 280 (84%)
- INFERRED: 54 (16%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*