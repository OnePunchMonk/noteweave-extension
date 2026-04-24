# Community 3

> 149 nodes

## Key Concepts

- **Tool** (47 connections) — `backend/services/agents/types.py`
- **ReACTAgent** (38 connections) — `backend/services/agents/base.py`
- **OrchestratorAgent** (11 connections) — `backend/services/agents/orchestrator.py`
- **ExplorationAgent** (11 connections) — `backend/services/agents/exploration.py`
- **search/pipeline.py ================== Orchestrates the full search pipeline:** (10 connections) — `backend/services/search/pipeline.py`
- **AgentResult** (10 connections) — `backend/services/agents/types.py`
- **pipeline.py** (9 connections) — `backend/services/search/pipeline.py`
- **filesystem.py** (9 connections) — `backend/services/tools/filesystem.py`
- **DraftAgent** (9 connections) — `backend/services/agents/draft.py`
- **ScopingAgent** (9 connections) — `backend/services/agents/scoping.py`
- **BaseSession** (9 connections) — `backend/core/session.py`
- **web.py** (8 connections) — `backend/services/tools/web.py`
- **._execute_tool()** (7 connections) — `backend/services/agents/base.py`
- **._run_openai()** (7 connections) — `backend/services/agents/base.py`
- **._run_anthropic()** (7 connections) — `backend/services/agents/base.py`
- **CodingAgent** (7 connections) — `backend/services/agents/coding.py`
- **Prepend conversation history to the user's message so the agent     has context** (5 connections) — `backend/services/pipeline.py`
- **Run the ReACT agent pipeline.** (5 connections) — `backend/services/pipeline.py`
- **analysis.py** (5 connections) — `backend/services/tools/analysis.py`
- **file_tools()** (5 connections) — `backend/services/tools/filesystem.py`
- **common.py** (5 connections) — `backend/services/tools/common.py`
- **routing.py** (5 connections) — `backend/services/tools/routing.py`
- **ReACTAgent** (5 connections)
- **base.py** (4 connections) — `backend/services/search/fusion/providers/base.py`
- **._request_permission()** (4 connections) — `backend/services/agents/base.py`
- *... and 124 more nodes in this community*

## Relationships

- [[Community 0]] (31 shared connections)
- [[Community 1]] (5 shared connections)
- [[Community 7]] (2 shared connections)
- [[Community 6]] (1 shared connections)
- [[Community 32]] (1 shared connections)
- [[Community 14]] (1 shared connections)

## Source Files

- `backend/core/session.py`
- `backend/services/agents/base.py`
- `backend/services/agents/coding.py`
- `backend/services/agents/draft.py`
- `backend/services/agents/exploration.py`
- `backend/services/agents/orchestrator.py`
- `backend/services/agents/prompts/base.py`
- `backend/services/agents/prompts/draft.py`
- `backend/services/agents/scoping.py`
- `backend/services/agents/types.py`
- `backend/services/pipeline.py`
- `backend/services/search/fusion/providers/base.py`
- `backend/services/search/pipeline.py`
- `backend/services/tools/analysis.py`
- `backend/services/tools/brief.py`
- `backend/services/tools/common.py`
- `backend/services/tools/datasets.py`
- `backend/services/tools/filesystem.py`
- `backend/services/tools/routing.py`
- `backend/services/tools/scoping_tools.py`

## Audit Trail

- EXTRACTED: 337 (67%)
- INFERRED: 166 (33%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*