# ReACTAgent

> God node · 34 connections · `backend/services/agents/base.py`

**Community:** [[Community 1]]

## Connections by Relation

### contains
- [[base.py]] `EXTRACTED`

### method
- [[._run_openai()]] `EXTRACTED`
- [[._run_anthropic()]] `EXTRACTED`
- [[._execute_tool()]] `EXTRACTED`
- [[._validate_finish()]] `EXTRACTED`
- [[._build_system_prompt()]] `EXTRACTED`
- [[.run()]] `EXTRACTED`
- [[._save_stage_context()]] `EXTRACTED`
- [[.__init__()]] `EXTRACTED`
- [[.register_tool()]] `EXTRACTED`
- [[._openai_tools()]] `EXTRACTED`
- [[._anthropic_tools()]] `EXTRACTED`
- [[._client_tool_call()]] `EXTRACTED`

### rationale_for
- [[Base ReACT agent using native tool calling.     Set `llm_provider = "anthropic"`]] `EXTRACTED`

### uses
- [[Tool]] `INFERRED`
- [[search/orchestrator.py ======================= End-to-end pipeline orchestrator.]] `INFERRED`
- [[DraftAgent]] `INFERRED`
- [[OrchestratorAgent]] `INFERRED`
- [[HypothesisAgent]] `INFERRED`
- [[CodingAgent]] `INFERRED`
- [[PlannerAgent]] `INFERRED`
- [[AgentResult]] `INFERRED`
- [[ReviewerAgent]] `INFERRED`
- [[agents/hypothesis.py — Hypothesis ReACT agent.  Uses the full search pipeline: s]] `INFERRED`
- [[prompts/draft.py Content sourced from noteweave/perform_sectional_writeup.py — t]] `INFERRED`
- [[Block writing main.tex directly — must use write_section + assemble_and_compile.]] `INFERRED`
- [[Reject finish if no sections were written or PDF wasn't compiled.]] `INFERRED`
- [[Save meaningful draft context — sections written, PDF path, conference.]] `INFERRED`
- [[agents/planner.py — Planner ReACT agent.  Gathers info from user, searches for d]] `INFERRED`
- [[Save a clean, readable ResearchBrief — not raw JSON dump.]] `INFERRED`
- [[agents/coding.py — Coding ReACT agent.  Implements experiments directly by writi]] `INFERRED`
- [[Save coding context with env info so next run skips setup.]] `INFERRED`
- [[Load env info from client's context_coding.md file.]] `INFERRED`
- [[prompts/reviewer.py Content sourced from noteweave/prompts/review.py — the same]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*