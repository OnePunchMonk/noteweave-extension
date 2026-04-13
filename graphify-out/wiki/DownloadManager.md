# DownloadManager

> God node · 53 connections · `backend/services/search/download_manager.py`

**Community:** [[Community 0]]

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
- [[DownloadsConfig]] `INFERRED`
- [[Orchestrator]] `INFERRED`
- [[deep_analysis/__init__.py ========================== Public API surface for the]] `INFERRED`
- [[AnalysisRunner]] `INFERRED`
- [[search/orchestrator.py ======================= End-to-end pipeline orchestrator.]] `INFERRED`
- [[RankedPaper]] `INFERRED`
- [[Remove duplicate papers by dedup_key. Prefer richer records.]] `INFERRED`
- [[Stateless pipeline orchestrator.      Each call to ``run()`` creates a new UUID-]] `INFERRED`
- [[Execute the full pipeline for a research brief.          Args:             brief]] `INFERRED`
- [[Search all enabled sources for all queries.]] `INFERRED`
- [[Save a comprehensive session manifest JSON.          This manifest tracks:]] `INFERRED`
- [[AnalysisEngine]] `INFERRED`
- [[search/recommender.py ====================== Generates an EXPERIMENTAL PLAN from]] `INFERRED`
- [[A paper with its trustworthiness ranking from Phase 1.]] `INFERRED`
- [[Two-phase recommendation engine:       Phase 1: Rank papers by trustworthiness f]] `INFERRED`
- [[Run the full recommendation pipeline.          Tries the new RecommenderEngine f]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*