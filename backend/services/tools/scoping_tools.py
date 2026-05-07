"""
services/tools/scoping_tools.py — Tools specific to the Scoping agent.

  finalize_scope : Emit a structured research brief the exploration agent
                   consumes verbatim. The brief includes pill (provider
                   routing), keywords, year filters, depth, and optional
                   persona_override.
  read_doc       : Open a document in the workspace (user-mentioned) and
                   return its text. Uses the existing client-side read_file
                   bridge — so any file the user's workspace exposes is
                   fair game.
"""
from __future__ import annotations

import json

from services.agents.types import Tool
from services.search.fusion.pills import pill_keys, resolve_pill

# Canonical provider keys understood by fusion_search. Keep in sync with
# services.search.fusion.fusion._PROVIDER_MODULES. We accept a couple of
# common aliases ("semantic_scholar", "ss" → "s2"; "hf" → "huggingface")
# because the LLM tends to spell them out.
_VALID_PROVIDERS = {
    "arxiv", "biorxiv", "chemrxiv", "clinicaltrials", "europepmc",
    "huggingface", "isrctn", "medrxiv", "openalex", "pubchem", "pubmed", "s2",
}
_PROVIDER_ALIASES = {
    "semantic_scholar": "s2",
    "semanticscholar": "s2",
    "ss": "s2",
    "hf": "huggingface",
    "hugging_face": "huggingface",
    "europe_pmc": "europepmc",
    "clinical_trials": "clinicaltrials",
    "bio_rxiv": "biorxiv",
    "med_rxiv": "medrxiv",
    "chem_rxiv": "chemrxiv",
    "pub_med": "pubmed",
    "pub_chem": "pubchem",
}


def _normalize_providers(raw: list | None) -> list[str]:
    """Normalize a list of provider names: lowercase, alias-resolve, dedupe.

    Returns [] for empty/None — fusion treats this as "use the pill default
    set" (i.e. all providers the pill maps to). Drops any unknown names
    silently rather than failing the whole brief.
    """
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        key = item.strip().lower().replace("-", "_").replace(" ", "_")
        key = _PROVIDER_ALIASES.get(key, key)
        if key in _VALID_PROVIDERS and key not in seen:
            out.append(key)
            seen.add(key)
    return out


def finalize_scope_tool() -> Tool:
    """Record the research brief that downstream exploration will consume."""

    async def _finalize_scope(
        session,
        research_question: str = "",
        pill: str = "general",
        keywords: list | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        sort: str = "relevance",
        depth: str = "thorough",
        persona_override: str = "",
        open_access_only: bool = False,
        notes: str = "",
        referenced_docs: list | None = None,
        providers: list | None = None,
        venue: str = "",
    ) -> str:
        # Validate pill — fall back to general if the LLM invents a key.
        if pill and not resolve_pill(pill):
            valid = pill_keys()[:8]
            return (
                f"Error: unknown pill {pill!r}. Pick from the known list "
                f"(samples: {', '.join(valid)}...) or use 'general'."
            )

        normalized_providers = _normalize_providers(providers)

        brief = {
            "research_question": research_question.strip(),
            "pill": pill or "general",
            "keywords": [str(k).strip() for k in (keywords or []) if str(k).strip()],
            "year_from": int(year_from) if isinstance(year_from, (int, float)) and year_from else None,
            "year_to": int(year_to) if isinstance(year_to, (int, float)) and year_to else None,
            "sort": sort if sort in ("relevance", "latest", "top_cited", "new") else "relevance",
            "depth": depth if depth in ("quick_scan", "thorough", "E3_on_top_papers") else "thorough",
            "persona_override": persona_override.strip() or None,
            "open_access_only": bool(open_access_only),
            "notes": notes.strip(),
            "referenced_docs": [str(d) for d in (referenced_docs or []) if d],
            # [] means "no restriction — let the pill's default provider set
            # decide". A non-empty list restricts fusion to exactly these.
            "providers": normalized_providers,
            # Venue: when set, exploration will pass this to search_papers,
            # which routes through the venue-cache (ES-filtered) path.
            # Examples: "NeurIPS", "CVPR 2023", "Nature Medicine", "ICLR".
            "venue": venue.strip() or None,
        }

        # Session state → exploration reads this on its next turn
        session.state["scope_brief"] = brief
        # Also mirror the pill separately so search_papers picks it up even
        # if the agent forgets to pass it explicitly.
        session.state["current_pill"] = brief["pill"]
        # Mirror provider restriction the same way — exploration's
        # search_papers picks this up as the default if the LLM doesn't
        # pass `providers` explicitly.
        session.state["preferred_providers"] = normalized_providers
        # Mirror venue too so search_papers can default to it.
        session.state["preferred_venue"] = brief["venue"]

        # The ReACT dispatcher already emitted the generic `action` event for
        # this tool call with the full args. The webview can key off
        # tool='finalize_scope' to render a brief card — see main.js.

        summary_parts = [
            f"Scope finalized. pill={brief['pill']}",
            f"keywords={brief['keywords'] or '[]'}",
            f"years={brief['year_from'] or '?'}..{brief['year_to'] or '?'}",
            f"depth={brief['depth']}",
        ]
        if normalized_providers:
            summary_parts.append(f"providers={normalized_providers}")
        return " | ".join(summary_parts)

    return Tool(
        name="finalize_scope",
        description=(
            "Record the research brief that exploration will consume. "
            "Call this ONCE after you've asked enough clarifying questions to "
            "confidently set the pill (routes the search), keywords, year range, "
            "and depth. After finalize_scope, the exploration agent takes over."
        ),
        parameters={
            "type": "object",
            "properties": {
                "research_question": {
                    "type": "string",
                    "description": "One-sentence restatement of what the user is actually trying to learn/do.",
                },
                "pill": {
                    "type": "string",
                    "description": (
                        "Research domain pill (e.g. artificial_intelligence, "
                        "molecular_cellular_biology, clinical_medicine, chemistry, "
                        "physics, statistics, economics_finance). Defaults to 'general'."
                    ),
                },
                "keywords": {
                    "type": "array", "items": {"type": "string"},
                    "description": "3-7 focused keywords/phrases for the fusion search.",
                },
                "year_from": {"type": "integer", "description": "Lower bound (inclusive). Optional."},
                "year_to": {"type": "integer", "description": "Upper bound (inclusive). Optional."},
                "sort": {
                    "type": "string",
                    "description": "relevance (default) | latest | top_cited | new",
                },
                "depth": {
                    "type": "string",
                    "description": (
                        "How thorough to be when exploration runs: "
                        "'quick_scan' (list + summaries only), "
                        "'thorough' (deep_analysis on top 3), "
                        "'E3_on_top_papers' (E3 on all user-selected top papers)."
                    ),
                },
                "persona_override": {
                    "type": "string",
                    "description": "Optional explicit reviewer persona to override the pill default.",
                },
                "open_access_only": {
                    "type": "boolean",
                    "description": "If true, prefer OA papers (may reduce recall).",
                },
                "notes": {
                    "type": "string",
                    "description": "Any qualitative context the exploration agent should see.",
                },
                "referenced_docs": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Workspace paths the user pointed us at while we were scoping.",
                },
                "providers": {
                    "type": "array", "items": {"type": "string"},
                    "description": (
                        "Provider restriction. Set ONLY if the user explicitly named "
                        "sources (e.g. 'arxiv only', 'just bioRxiv and PubMed'). When "
                        "empty/omitted, search uses gemini grounded + native local arXiv "
                        "(default hybrid). Valid keys: arxiv, biorxiv, chemrxiv, "
                        "clinicaltrials, europepmc, huggingface, isrctn, medrxiv, "
                        "openalex, pubchem, pubmed, s2."
                    ),
                },
                "venue": {
                    "type": "string",
                    "description": (
                        "Conference or journal name when the user wants papers from "
                        "a specific venue (e.g. 'NeurIPS', 'CVPR 2023', 'Nature Medicine'). "
                        "When set, search filters by venue using the local enriched ES "
                        "index, falling back to live S2 if the cache misses. Leave empty "
                        "if the user said 'any venue' or didn't mention one."
                    ),
                },
            },
            "required": ["research_question", "pill"],
        },
        execute=_finalize_scope,
    )


def read_doc_tool(agent_name: str) -> Tool:
    """Read a document from the user's workspace via the client-side bridge.

    Thin wrapper over the existing read_file client-side tool so scoping
    gets a clear-named affordance for "pull context from a doc the user
    mentioned", distinct from exploration's file-reading patterns.
    """

    async def _read_doc(session, path: str = "", max_chars: int = 8000) -> str:
        if not path:
            return "Error: path is required."
        try:
            await session.send_action(
                agent_name, "read_file",
                {"path": path, "offset": 0, "limit": int(max_chars)},
            )
            content = await session.wait_observation("read_file", timeout=15)
            if not content:
                return f"No content returned for {path}."
            if len(content) > max_chars:
                return content[:max_chars] + f"\n... (truncated, {len(content)} chars total)"
            return content
        except Exception as e:
            return f"Error reading {path}: {e}"

    return Tool(
        name="read_doc",
        description=(
            "Read a workspace document the user mentioned (e.g. a notes file, "
            "a markdown brief, a results.csv). Returns text for scoping "
            "context — NOT for agent-written analysis."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path in the user's workspace."},
                "max_chars": {"type": "integer", "description": "Truncation cap (default 8000)."},
            },
            "required": ["path"],
        },
        execute=_read_doc,
    )
