# Community 15

> 18 nodes

## Key Concepts

- **paper_selector.py** (10 connections) — `backend/services/search/paper_selector.py`
- **reranker.py** (10 connections) — `backend/services/search/reranker.py`
- **query_generator.py** (8 connections) — `backend/services/search/query_generator.py`
- **rerank()** (6 connections) — `backend/services/search/reranker.py`
- **llm_client.py** (6 connections) — `backend/services/search/llm_client.py`
- **select_papers()** (5 connections) — `backend/services/search/paper_selector.py`
- **generate_queries()** (5 connections) — `backend/services/search/query_generator.py`
- **_build_paper_block()** (3 connections) — `backend/services/search/paper_selector.py`
- **_parse_selection()** (3 connections) — `backend/services/search/paper_selector.py`
- **_build_paper_block()** (3 connections) — `backend/services/search/reranker.py`
- **_parse_rankings()** (3 connections) — `backend/services/search/reranker.py`
- **_apply_scores()** (3 connections) — `backend/services/search/reranker.py`
- **_parse_response()** (3 connections) — `backend/services/search/query_generator.py`
- **_validate_queries()** (3 connections) — `backend/services/search/query_generator.py`
- **_pick_key()** (2 connections) — `backend/services/search/paper_selector.py`
- **_pick_key()** (2 connections) — `backend/services/search/reranker.py`
- **_pick_key()** (2 connections) — `backend/services/search/query_generator.py`
- **search/llm_client.py ==================== Thin, provider-agnostic LLM wrapper fo** (1 connections) — `backend/services/search/llm_client.py`

## Relationships

- [[Community 0]] (20 shared connections)
- [[Community 4]] (3 shared connections)
- [[Community 7]] (1 shared connections)

## Source Files

- `backend/services/search/llm_client.py`
- `backend/services/search/paper_selector.py`
- `backend/services/search/query_generator.py`
- `backend/services/search/reranker.py`

## Audit Trail

- EXTRACTED: 78 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*