# Community 1

> 122 nodes

## Key Concepts

- **ReACTAgent** (34 connections) — `backend/services/agents/base.py`
- **Tool** (28 connections) — `backend/services/agents/types.py`
- **DraftAgent** (11 connections) — `backend/services/agents/draft.py`
- **OrchestratorAgent** (9 connections) — `backend/services/agents/orchestrator.py`
- **HypothesisAgent** (9 connections) — `backend/services/agents/hypothesis.py`
- **CodingAgent** (9 connections) — `backend/services/agents/coding.py`
- **Run the ReACT agent pipeline.** (8 connections) — `backend/services/pipeline.py`
- **PlannerAgent** (8 connections) — `backend/services/agents/planner.py`
- **services/tools/search.py — Paper search pipeline tool.  Wraps the resxiv Orchest** (7 connections) — `backend/services/tools/search.py`
- **Full resxiv pipeline: search → rerank → select → download → E3 analysis → recomm** (7 connections) — `backend/services/tools/search.py`
- **Run resxiv Orchestrator.run() — the full end-to-end pipeline.** (7 connections) — `backend/services/tools/search.py`
- **Copy papers, analyses, and recommendations to client workspace, then clean up se** (7 connections) — `backend/services/tools/search.py`
- **._run_openai()** (7 connections) — `backend/services/agents/base.py`
- **._run_anthropic()** (7 connections) — `backend/services/agents/base.py`
- **AgentResult** (7 connections) — `backend/services/agents/types.py`
- **ReviewerAgent** (7 connections) — `backend/services/agents/reviewer.py`
- **ReACTAgent** (6 connections)
- **planner.py** (5 connections) — `backend/services/agents/prompts/planner.py`
- **analysis.py** (5 connections) — `backend/services/tools/analysis.py`
- **routing.py** (5 connections) — `backend/services/tools/routing.py`
- **._execute_tool()** (5 connections) — `backend/services/agents/base.py`
- **search.py** (4 connections) — `backend/services/tools/search.py`
- **web.py** (4 connections) — `backend/services/tools/web.py`
- **._validate_finish()** (4 connections) — `backend/services/agents/base.py`
- **PlannerDecision** (3 connections) — `backend/schemas/planner.py`
- *... and 97 more nodes in this community*

## Relationships

- [[Community 0]] (22 shared connections)
- [[Community 4]] (8 shared connections)
- [[Community 2]] (4 shared connections)
- [[Community 22]] (2 shared connections)
- [[Community 7]] (1 shared connections)
- [[Community 6]] (1 shared connections)
- [[Community 27]] (1 shared connections)

## Source Files

- `backend/schemas/planner.py`
- `backend/services/agents/base.py`
- `backend/services/agents/coding.py`
- `backend/services/agents/draft.py`
- `backend/services/agents/hypothesis.py`
- `backend/services/agents/orchestrator.py`
- `backend/services/agents/planner.py`
- `backend/services/agents/prompts/base.py`
- `backend/services/agents/prompts/draft.py`
- `backend/services/agents/prompts/planner.py`
- `backend/services/agents/prompts/reviewer.py`
- `backend/services/agents/reviewer.py`
- `backend/services/agents/types.py`
- `backend/services/pipeline.py`
- `backend/services/tools/analysis.py`
- `backend/services/tools/brief.py`
- `backend/services/tools/common.py`
- `backend/services/tools/datasets.py`
- `backend/services/tools/routing.py`
- `backend/services/tools/search.py`

## Audit Trail

- EXTRACTED: 265 (66%)
- INFERRED: 134 (34%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*