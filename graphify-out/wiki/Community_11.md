# Community 11

> 32 nodes · cohesion 0.09

## Key Concepts

- **SemanticScholarSearchTool** (12 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **BaseTool** (11 connections) — `backend/services/ideation/tools/base_tool.py`
- **semantic_scholar.py** (5 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **search_and_download_pdfs()** (5 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **search_for_papers()** (5 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **Extractor removed — deep analysis now handled by E3 critic in the pipeline.** (5 connections) — `backend/services/ideation/temp_free.py`
- **ABC** (4 connections)
- **AgentAction** (4 connections) — `backend/schemas/ideation.py`
- **base_tool.py** (3 connections) — `backend/services/ideation/tools/base_tool.py`
- **IdeaOutput** (3 connections) — `backend/schemas/ideation.py`
- **.download_pdfs()** (3 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **._parse_s2_response()** (3 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **.search_for_papers()** (3 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **.use_tool()** (3 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **_run_extractor_on_pdfs()** (3 connections) — `backend/services/ideation/temp_free.py`
- **ideation.py** (2 connections) — `backend/schemas/ideation.py`
- **Download open-access PDFs for papers that have them.         Returns list of loc** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **Standalone convenience function wrapping SemanticScholarSearchTool.** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **Search S2, download open-access PDFs, return (papers, downloaded_paths).** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **Parse S2 response, handling concatenated JSON from curl retries.** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **.format_papers()** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **_truncate_query()** (2 connections) — `backend/services/ideation/tools/semantic_scholar.py`
- **temp_free.py** (2 connections) — `backend/services/ideation/temp_free.py`
- **generate_temp_free_idea()** (2 connections) — `backend/services/ideation/temp_free.py`
- **.__init__()** (1 connections) — `backend/services/ideation/tools/base_tool.py`
- *... and 7 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/schemas/ideation.py`
- `backend/services/ideation/temp_free.py`
- `backend/services/ideation/tools/base_tool.py`
- `backend/services/ideation/tools/semantic_scholar.py`

## Audit Trail

- EXTRACTED: 78 (80%)
- INFERRED: 20 (20%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*