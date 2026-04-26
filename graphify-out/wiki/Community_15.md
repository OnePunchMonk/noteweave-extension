# Community 15

> 28 nodes

## Key Concepts

- **AppConfig** (16 connections) — `backend/services/llm/config.py`
- **LLMModelConfig** (13 connections) — `backend/services/llm/config.py`
- **llm_provider.py** (8 connections) — `backend/services/llm/llm_provider.py`
- **.complete_stream()** (7 connections) — `backend/services/llm/llm_provider.py`
- **.complete()** (6 connections) — `backend/services/llm/llm_provider.py`
- **._dispatch()** (4 connections) — `backend/services/llm/llm_provider.py`
- **._log_usage()** (4 connections) — `backend/services/llm/llm_provider.py`
- **.complete_raw()** (3 connections) — `backend/services/llm/llm_provider.py`
- **core/llm_provider.py ==================== Unified, provider-agnostic LLM client.** (3 connections) — `backend/services/llm/llm_provider.py`
- **Activate per-call token logging for the current async/thread context.** (3 connections) — `backend/services/llm/llm_provider.py`
- **Deactivate token logging.** (3 connections) — `backend/services/llm/llm_provider.py`
- **Provider-agnostic text completion client.      Instantiate via from_config() for** (3 connections) — `backend/services/llm/llm_provider.py`
- **Single system+user turn with automatic retry.          Returns:             Raw** (3 connections) — `backend/services/llm/llm_provider.py`
- **Single-prompt completion (no system/user split).         Useful for providers th** (3 connections) — `backend/services/llm/llm_provider.py`
- **Streaming variant: fires `on_chunk(str)` for each text delta, then         retur** (3 connections) — `backend/services/llm/llm_provider.py`
- **Route to the appropriate provider implementation.** (3 connections) — `backend/services/llm/llm_provider.py`
- **Append one JSON line to runs/<session_id>/llm_usage.jsonl if context is set.** (3 connections) — `backend/services/llm/llm_provider.py`
- **.get_api_key()** (2 connections) — `backend/services/llm/config.py`
- **set_usage_context()** (2 connections) — `backend/services/llm/llm_provider.py`
- **clear_usage_context()** (2 connections) — `backend/services/llm/llm_provider.py`
- **._stream_openai()** (2 connections) — `backend/services/llm/llm_provider.py`
- **._stream_anthropic()** (2 connections) — `backend/services/llm/llm_provider.py`
- **Create an LLMProvider from AppConfig + LLMModelConfig.          Resolves API key** (2 connections) — `backend/services/llm/llm_provider.py`
- **Configuration for a single LLM provider/model pair.** (1 connections) — `backend/services/llm/config.py`
- **Top-level configuration for the entire pipeline.      All modules receive this (** (1 connections) — `backend/services/llm/config.py`
- *... and 3 more nodes in this community*

## Relationships

- [[Community 0]] (17 shared connections)

## Source Files

- `backend/services/llm/config.py`
- `backend/services/llm/llm_provider.py`

## Audit Trail

- EXTRACTED: 62 (59%)
- INFERRED: 43 (41%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*