# DownloadManager

> God node · 59 connections · `backend/services/search/download_manager.py`

## Connections by Relation

### contains
- [[download_manager.py]] `EXTRACTED`

### method
- [[.ensure_paper()]] `EXTRACTED`
- [[.load_record()]] `EXTRACTED`
- [[._download_pdf()]] `EXTRACTED`
- [[._save_record()]] `EXTRACTED`
- [[.save_analysis()]] `EXTRACTED`
- [[.is_pdf_downloaded()]] `EXTRACTED`
- [[.is_analysis_done()]] `EXTRACTED`
- [[.find_by_title()]] `EXTRACTED`
- [[.is_cached()]] `EXTRACTED`
- [[.save_analysis_json()]] `EXTRACTED`
- [[.list_all_slugs()]] `EXTRACTED`
- [[.__init__()]] `EXTRACTED`

### rationale_for
- [[Manages paper downloads and metadata persistence.      Instantiate with a config]] `EXTRACTED`

### uses
- [[SearchConfig]] `INFERRED`
- [[Paper]] `INFERRED`
- [[PaperRecord]] `INFERRED`
- [[Recommender]] `INFERRED`
- [[Orchestrator]] `INFERRED`
- [[DownloadsConfig]] `INFERRED`
- [[deep_analysis/__init__.py ========================== Public API surface for the]] `INFERRED`
- [[AnalysisRunner]] `INFERRED`
- [[search/orchestrator.py ======================= End-to-end pipeline orchestrator.]] `INFERRED`
- [[RankedPaper]] `INFERRED`
- [[services/tools/exploration_tools.py — Granular tools for the Exploration agent.]] `INFERRED`
- [[Search Semantic Scholar and/or arXiv with a single query.]] `INFERRED`
- [[Download a paper's PDF and extract text with PyMuPDF.]] `INFERRED`
- [[Run E3 enhanced two-pass critic on paper text.]] `INFERRED`
- [[Generate an experimental plan (instructions.md) from analyzed papers.]] `INFERRED`
- [[Fallback: generate instructions via direct LLM call if recommender fails.]] `INFERRED`
- [[Remove duplicate papers by dedup_key. Prefer richer records.]] `INFERRED`
- [[Stateless pipeline orchestrator.      Each call to ``run()`` creates a new UUID-]] `INFERRED`
- [[Execute the full pipeline for a research brief.          Args:             brief]] `INFERRED`
- [[Search all enabled sources for all queries.]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*