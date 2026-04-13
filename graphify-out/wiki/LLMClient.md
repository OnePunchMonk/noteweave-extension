# LLMClient

> God node · 39 connections · `backend/services/search/llm_client.py`

**Community:** [[Community 0]]

## Connections by Relation

### contains
- [[llm_client.py]] `EXTRACTED`

### method
- [[.complete()]] `EXTRACTED`
- [[.__init__()]] `EXTRACTED`
- [[._openai()]] `EXTRACTED`
- [[._anthropic()]] `EXTRACTED`
- [[._gemini()]] `EXTRACTED`
- [[._env_key()]] `EXTRACTED`
- [[._validate_provider()]] `EXTRACTED`

### rationale_for
- [[Provider-agnostic text completion client.      Args:         provider:    "opena]] `EXTRACTED`

### uses
- [[Recommender]] `INFERRED`
- [[RankedPaper]] `INFERRED`
- [[search/recommender.py ====================== Generates an EXPERIMENTAL PLAN from]] `INFERRED`
- [[A paper with its trustworthiness ranking from Phase 1.]] `INFERRED`
- [[Two-phase recommendation engine:       Phase 1: Rank papers by trustworthiness f]] `INFERRED`
- [[Run the full recommendation pipeline.          Tries the new RecommenderEngine f]] `INFERRED`
- [[Use the new RecommenderEngine with core.LLMProvider.]] `INFERRED`
- [[Legacy recommendation path (original implementation).]] `INFERRED`
- [[Have Haiku rank papers by trustworthiness based on deep-analysis.          Args:]] `INFERRED`
- [[Generate the action plan Markdown from high-signal papers.          Args:]] `INFERRED`
- [[Create an LLM client from recommendation config.]] `INFERRED`
- [[Resolve API key for the recommendation provider.]] `INFERRED`
- [[Load analysis text for each paper from disk (markdown or text).]] `INFERRED`
- [[Format papers for the trustworthiness ranking prompt.]] `INFERRED`
- [[Format selected papers for the action plan prompt, including all         impleme]] `INFERRED`
- [[Build the metadata header for the Markdown file.]] `INFERRED`
- [[Parse LLM ranking JSON response.]] `INFERRED`
- [[search/paper_selector.py ========================= LLM-powered paper selection:]] `INFERRED`
- [[Use an LLM to select the minimum sufficient set of papers.      Args:         pa]] `INFERRED`
- [[Format papers for the selection prompt.]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*