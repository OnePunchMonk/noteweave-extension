# Community 26

> 11 nodes

## Key Concepts

- **tools_e3.py** (6 connections) — `backend/services/agents/tools_e3.py`
- **run_e3_critic()** (5 connections) — `backend/services/agents/tools_e3.py`
- **_llm_fallback_review()** (3 connections) — `backend/services/agents/tools_e3.py`
- **_text_to_sections()** (3 connections) — `backend/services/agents/tools_e3.py`
- **_format_review()** (3 connections) — `backend/services/agents/tools_e3.py`
- **agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents.** (1 connections) — `backend/services/agents/tools_e3.py`
- **Run E3 enhanced two-pass critic on text content.      Args:         text: Paper/** (1 connections) — `backend/services/agents/tools_e3.py`
- **Fallback: LLM-based review when E3 is unavailable.** (1 connections) — `backend/services/agents/tools_e3.py`
- **Convert text to {section_name: text} dict for E3.** (1 connections) — `backend/services/agents/tools_e3.py`
- **Format E3 review result into readable text.** (1 connections) — `backend/services/agents/tools_e3.py`
- **# NOTE: we intentionally don't send the first 500 chars again here —** (1 connections) — `backend/services/agents/tools_e3.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/services/agents/tools_e3.py`

## Audit Trail

- EXTRACTED: 26 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*