# Paper

> God node · 64 connections · `backend/services/search/models.py`

**Community:** [[Community 0]]

## Connections by Relation

### contains
- [[models.py]] `EXTRACTED`

### method
- [[.dedup_key()]] `EXTRACTED`

### rationale_for
- [[Canonical paper record. Every source client (S2, arxiv) maps to this.     Fields]] `EXTRACTED`

### uses
- [[DownloadManager]] `INFERRED`
- [[Orchestrator]] `INFERRED`
- [[deep_analysis/__init__.py ========================== Public API surface for the]] `INFERRED`
- [[search/pipeline.py ================== Orchestrates the full search pipeline:]] `INFERRED`
- [[search/orchestrator.py ======================= End-to-end pipeline orchestrator.]] `INFERRED`
- [[Remove duplicate papers by dedup_key. Prefer richer records.]] `INFERRED`
- [[Stateless pipeline orchestrator.      Each call to ``run()`` creates a new UUID-]] `INFERRED`
- [[Execute the full pipeline for a research brief.          Args:             brief]] `INFERRED`
- [[Search all enabled sources for all queries.]] `INFERRED`
- [[Save a comprehensive session manifest JSON.          This manifest tracks:]] `INFERRED`
- [[EmbeddingRerankerStage]] `INFERRED`
- [[LLMRerankerStage]] `INFERRED`
- [[RerankerStage]] `INFERRED`
- [[search/paper_selector.py ========================= LLM-powered paper selection:]] `INFERRED`
- [[Use an LLM to select the minimum sufficient set of papers.      Args:         pa]] `INFERRED`
- [[Format papers for the selection prompt.]] `INFERRED`
- [[Parse LLM response into a list of valid paper indices.]] `INFERRED`
- [[search/reranker.py ================== LLM-based paper reranker.  Takes the pool]] `INFERRED`
- [[Score and rank papers by relevance to the research brief.      Args:         pap]] `INFERRED`
- [[Format papers as a numbered list for the prompt.]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*