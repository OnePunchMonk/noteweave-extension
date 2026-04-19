# Community 5

> 105 nodes · cohesion 0.03

## Key Concepts

- **Tool** (34 connections) — `backend/services/agents/types.py`
- **ReACTAgent** (31 connections) — `backend/services/agents/base.py`
- **ExplorationAgent** (10 connections) — `backend/services/agents/exploration.py`
- **OrchestratorAgent** (10 connections) — `backend/services/agents/orchestrator.py`
- **DraftAgent** (9 connections) — `backend/services/agents/draft.py`
- **pipeline.py** (9 connections) — `backend/services/search/pipeline.py`
- **BaseSession** (9 connections) — `backend/core/session.py`
- **._run_anthropic()** (7 connections) — `backend/services/agents/base.py`
- **._run_openai()** (7 connections) — `backend/services/agents/base.py`
- **CodingAgent** (7 connections) — `backend/services/agents/coding.py`
- **AgentResult** (7 connections) — `backend/services/agents/types.py`
- **analysis.py** (5 connections) — `backend/services/tools/analysis.py`
- **._execute_tool()** (5 connections) — `backend/services/agents/base.py`
- **routing.py** (5 connections) — `backend/services/tools/routing.py`
- **._validate_finish()** (4 connections) — `backend/services/agents/base.py`
- **_deduplicate()** (4 connections) — `backend/services/search/pipeline.py`
- **Prepend conversation history to the user's message so the agent     has context** (4 connections) — `backend/services/pipeline.py`
- **Run the ReACT agent pipeline.** (4 connections) — `backend/services/pipeline.py`
- **ReACTAgent** (4 connections)
- **web.py** (4 connections) — `backend/services/tools/web.py`
- **base.py** (3 connections) — `backend/services/agents/prompts/base.py`
- **prompts/base.py — Prompt builder with caching-friendly structure.  All prompts f** (3 connections) — `backend/services/agents/prompts/base.py`
- **Override in subclass to reject premature finish. Return error string to reject,** (3 connections) — `backend/services/agents/base.py`
- **Base ReACT agent using native tool calling.     Set `llm_provider = "anthropic"`** (3 connections) — `backend/services/agents/base.py`
- **Execute a tool and return the observation string.** (3 connections) — `backend/services/agents/base.py`
- *... and 80 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/core/session.py`
- `backend/services/agents/base.py`
- `backend/services/agents/coding.py`
- `backend/services/agents/draft.py`
- `backend/services/agents/exploration.py`
- `backend/services/agents/orchestrator.py`
- `backend/services/agents/prompts/base.py`
- `backend/services/agents/prompts/draft.py`
- `backend/services/agents/types.py`
- `backend/services/pipeline.py`
- `backend/services/search/pipeline.py`
- `backend/services/tools/analysis.py`
- `backend/services/tools/brief.py`
- `backend/services/tools/common.py`
- `backend/services/tools/datasets.py`
- `backend/services/tools/routing.py`
- `backend/services/tools/web.py`

## Audit Trail

- EXTRACTED: 241 (69%)
- INFERRED: 108 (31%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*