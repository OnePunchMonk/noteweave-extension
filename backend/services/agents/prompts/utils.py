"""Prompts for small utility LLM calls — chat title generation, transcript
compaction. Originally inline in `utils/chat_title.py` and `utils/compaction.py`.
"""

CHAT_TITLE_SYSTEM_PROMPT = (
    "You generate a short title (3-6 words, Title Case, no trailing punctuation) "
    "for a chat between a researcher and an AI research assistant. "
    "The title must describe the TOPIC of the conversation. "
    "Do NOT wrap the title in quotes. Do NOT prefix with 'Title:'. "
    "Respond with the title only."
)

def scoping_handoff_brief(scope_brief: dict) -> str:
    """Build a short briefing the orchestrator can hand to exploration.

    Format follows Anthropic's research-agent pattern (June 2025): structured
    facts + a one-line action directive + a pointer to the disk artifact.
    Kept under ~600 chars so it reads as a tight memo, not a wall of text.
    """
    if not isinstance(scope_brief, dict) or not scope_brief.get("pill"):
        return ""
    pill = scope_brief.get("pill", "")
    rq = (scope_brief.get("research_question") or "").strip()
    keywords = scope_brief.get("keywords") or []
    yf, yt = scope_brief.get("year_from"), scope_brief.get("year_to")
    depth = scope_brief.get("depth", "thorough")
    venue = scope_brief.get("preferred_venue") or ""
    providers = scope_brief.get("providers") or []
    persona = scope_brief.get("persona_override") or ""

    lines = ["[handoff from scoping → exploration]"]
    if rq:
        lines.append(f"- Research question: {rq[:240]}")
    lines.append(f"- Pill: {pill} | Depth: {depth}")
    if keywords:
        lines.append(f"- Keywords: {', '.join(str(k) for k in keywords[:8])}")
    if yf or yt:
        lines.append(f"- Year range: {yf or '…'}–{yt or '…'}")
    if venue:
        lines.append(f"- Preferred venue: {venue}")
    if providers:
        lines.append(f"- Provider whitelist: {', '.join(providers[:6])}")
    if persona:
        lines.append(f"- Reviewer persona: {persona[:120]}")
    lines.append("- Action: search_papers_v2 with the pill+keywords above; do NOT re-ask the user for scope.")
    lines.append("- Full brief on disk: `.noteweave/context_scoping.md`")
    return "\n".join(lines)


def exploration_handoff_brief(state: dict) -> str:
    """Build a short briefing summarising what exploration produced.

    Used when exploration hands control back / the orchestrator chains into
    a follow-up agent. Captures: scope context, what searches ran, papers
    surfaced, papers analyzed, whether instructions were generated.
    """
    if not isinstance(state, dict):
        return ""
    scope = state.get("scope_brief") or {}
    papers = state.get("papers") or state.get("found_papers") or []
    analyses = state.get("analyses") or {}
    instructions = state.get("instructions_md") or ""

    if not (scope or papers or analyses):
        return ""

    lines = ["[handoff from exploration]"]
    if scope.get("pill"):
        rq = (scope.get("research_question") or "").strip()
        if rq:
            lines.append(f"- Goal: {rq[:200]}")
        lines.append(f"- Pill: {scope.get('pill')} | Depth: {scope.get('depth', 'thorough')}")
    if papers:
        lines.append(f"- Papers surfaced: {len(papers)}")
        for p in papers[:5]:
            t = (p.get("title") or "").strip()
            if t:
                lines.append(f"   • {t[:100]}")
    if analyses:
        lines.append(f"- Papers deeply analyzed: {len(analyses)}")
        for t in list(analyses.keys())[:5]:
            lines.append(f"   • {t[:100]}")
    if instructions:
        lines.append(f"- Experimental plan: generated ({len(instructions)} chars at `.noteweave/instructions.md`)")
    lines.append("- Full detail on disk: `.noteweave/context_exploration.md`, `.noteweave/analysis.md`, `.noteweave/papers/<slug>/analysis.md`")
    return "\n".join(lines)


def current_user_instruction_block(instruction: str) -> str:
    """Build the recency-anchor block appended to the system prompt.

    Used by `ReACTAgent._build_system_prompt` so the model has an explicit,
    XML-tagged copy of the user's most recent message and a directive to
    prefer it over older history when there's a conflict.
    """
    text = (instruction or "").strip()
    if not text:
        return ""
    if len(text) > 2000:
        text = text[:2000].rstrip() + "…"
    return (
        "\n\n## Current user instruction\n"
        "The user's MOST RECENT message in this conversation is below. "
        "Earlier turns are context; if anything in the history conflicts "
        "with this message, follow this message.\n"
        f"<current_user_instruction>\n{text}\n</current_user_instruction>"
    )


# Suffix the orchestrator appends to its task prompt so the routing LLM
# does not let stale pipeline state (e.g. `papers: SET` from earlier turns)
# override the user's current message when they pivot.
ORCHESTRATOR_STATE_RECENCY_NOTE = (
    "Note: pipeline state is cumulative across this whole session — "
    "if the user's CURRENT message asks for something different from "
    "what state suggests (e.g. a new topic, a new paper not in the "
    "list, a pivot), follow the user's message and route accordingly. "
    "Do not let stale `papers: SET` style state override a fresh ask."
)


COMPACTION_SYSTEM_PROMPT = (
    "You are a context compactor. Given a chat transcript between a "
    "researcher (user) and an AI research assistant, produce a concise "
    "TL;DR (~200-350 words) in TWO labeled sections.\n\n"
    "## Background\n"
    "Past tense, third-person prose covering:\n"
    "- the user's research goal / scoping decisions (pill, depth, etc),\n"
    "- papers that were found / read / analyzed (titles only),\n"
    "- key conclusions or decisions reached.\n\n"
    "## Recent decisions\n"
    "A bulleted list of the user's most recent 2-3 pivots, course "
    "corrections, or new asks — phrased as imperatives the assistant "
    "should still be honoring (\"focus on linear attention\", \"switch "
    "to MoE instead of dense\", \"use only NeurIPS papers\"). These "
    "are load-bearing for the next turn — DO NOT smear them into the "
    "Background prose.\n\n"
    "Skip greetings, identity questions, and small talk. Output the "
    "two sections only — no preamble, no closing remarks. If there "
    "are no clear recent decisions, omit that section entirely."
)
