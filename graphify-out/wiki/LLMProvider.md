# LLMProvider

> God node · 38 connections · `backend/services/llm/llm_provider.py`

## Connections by Relation

### contains
- [[llm_provider.py]] `EXTRACTED`

### method
- [[.complete()]] `EXTRACTED`
- [[.complete_raw()]] `EXTRACTED`
- [[._dispatch()]] `EXTRACTED`
- [[._log_usage()]] `EXTRACTED`
- [[.__init__()]] `EXTRACTED`
- [[._validate_provider()]] `EXTRACTED`
- [[._call_openai()]] `EXTRACTED`
- [[._call_anthropic()]] `EXTRACTED`
- [[._call_gemini()]] `EXTRACTED`

### rationale_for
- [[Provider-agnostic text completion client.      Instantiate via from_config() for]] `EXTRACTED`

### uses
- [[Recommender]] `INFERRED`
- [[deep_analysis/__init__.py ========================== Public API surface for the]] `INFERRED`
- [[AppConfig]] `INFERRED`
- [[LLMModelConfig]] `INFERRED`
- [[RankedPaper]] `INFERRED`
- [[services/tools/exploration_tools.py — Granular tools for the Exploration agent.]] `INFERRED`
- [[Search Semantic Scholar and/or arXiv with a single query.]] `INFERRED`
- [[Download a paper's PDF and extract text with PyMuPDF.]] `INFERRED`
- [[Run E3 enhanced two-pass critic on paper text.]] `INFERRED`
- [[Generate an experimental plan (instructions.md) from analyzed papers.]] `INFERRED`
- [[Fallback: generate instructions via direct LLM call if recommender fails.]] `INFERRED`
- [[search/recommender.py ====================== Generates an EXPERIMENTAL PLAN from]] `INFERRED`
- [[A paper with its trustworthiness ranking from Phase 1.]] `INFERRED`
- [[Two-phase recommendation engine:       Phase 1: Rank papers by trustworthiness f]] `INFERRED`
- [[Run the full recommendation pipeline.          Tries the new RecommenderEngine f]] `INFERRED`
- [[Use the new RecommenderEngine with core.LLMProvider.]] `INFERRED`
- [[Legacy recommendation path (original implementation).]] `INFERRED`
- [[Have Haiku rank papers by trustworthiness based on deep-analysis.          Args:]] `INFERRED`
- [[Generate the action plan Markdown from high-signal papers.          Args:]] `INFERRED`
- [[Create an LLM client from recommendation config.]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*