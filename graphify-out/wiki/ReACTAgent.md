# ReACTAgent

> God node · 31 connections · `backend/services/agents/base.py`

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
- [[OrchestratorAgent]] `INFERRED`
- [[ExplorationAgent]] `INFERRED`
- [[DraftAgent]] `INFERRED`
- [[AgentResult]] `INFERRED`
- [[CodingAgent]] `INFERRED`
- [[prompts/draft.py Content sourced from noteweave/perform_sectional_writeup.py — t]] `INFERRED`
- [[Block writing main.tex directly — must use write_section + assemble_and_compile.]] `INFERRED`
- [[Reject finish if no sections were written or PDF wasn't compiled.]] `INFERRED`
- [[Save meaningful draft context — sections written, PDF path, conference.]] `INFERRED`
- [[agents/coding.py — Coding ReACT agent.  Implements experiments directly by writi]] `INFERRED`
- [[Save coding context with env info so next run skips setup.]] `INFERRED`
- [[Load env info from client's context_coding.md file.]] `INFERRED`
- [[agents/exploration.py — Exploration ReACT agent.  Merges the old planner + hypot]] `INFERRED`
- [[Try to recover a brief from .noteweave/context_planner.md on the client.]] `INFERRED`
- [[Write context files (also writes planner/hypothesis context for future execution]] `INFERRED`

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*