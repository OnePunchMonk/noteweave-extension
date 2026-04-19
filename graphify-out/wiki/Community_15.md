# Community 15

> 16 nodes · cohesion 0.20

## Key Concepts

- **llm.py** (10 connections) — `backend/services/ideation/llm.py`
- **_current_backend()** (5 connections) — `backend/services/ideation/llm.py`
- **get_batch_responses_from_llm()** (5 connections) — `backend/services/ideation/llm.py`
- **get_structured_response_from_llm()** (5 connections) — `backend/services/ideation/llm.py`
- **_ollama_chat()** (5 connections) — `backend/services/ideation/llm.py`
- **_openai_chat()** (4 connections) — `backend/services/ideation/llm.py`
- **create_client()** (3 connections) — `backend/services/ideation/llm.py`
- **get_response_from_llm()** (2 connections) — `backend/services/ideation/llm.py`
- **_gpu_env_for_model()** (2 connections) — `backend/services/ideation/llm.py`
- **extract_json_between_markers()** (1 connections) — `backend/services/ideation/llm.py`
- **noteweave/llm.py ──────────────── Unified LLM helpers for NoteWeave.  Backend is** (1 connections) — `backend/services/ideation/llm.py`
- **Call Ollama /api/chat via streaming curl. Returns full response string.** (1 connections) — `backend/services/ideation/llm.py`
- **Call OpenAI gpt-5.4-nano with streaming. Tokens printed to stderr as they arrive** (1 connections) — `backend/services/ideation/llm.py`
- **Read the backend from env (can be changed at startup by CLI).** (1 connections) — `backend/services/ideation/llm.py`
- **Call LLM with a Pydantic schema for structured output.     - Ollama: uses `forma** (1 connections) — `backend/services/ideation/llm.py`
- **Create a placeholder client for the given model name.     For close-source mode,** (1 connections) — `backend/services/ideation/llm.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/services/ideation/llm.py`

## Audit Trail

- EXTRACTED: 48 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*