"""
services/tools/analysis.py — E3 deep analysis tools.

Used by hypothesis agent (analyze downloaded papers) and reviewer (review our draft).
"""
from __future__ import annotations

from services.agents.types import Tool


def e3_critic_tool() -> Tool:
    """Run E3 enhanced two-pass critic on a paper or text."""
    return Tool(
        name="run_e3_critic",
        description=(
            "Run E3 enhanced two-pass critic on a paper or text. "
            "Use this to deeply analyze a specific paper's content. "
            "Returns a 13-section structured review."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Paper content to analyze"},
                "domain": {"type": "string", "description": "Research domain (auto, nlp, cv, rl)"},
                "title": {"type": "string", "description": "Paper title for display"},
            },
            "required": ["text", "domain", "title"],
        },
        execute=_run_e3_critic,
    )


def review_with_e3_tool() -> Tool:
    """Run E3 critic specifically on our paper draft."""
    return Tool(
        name="review_with_e3",
        description=(
            "Run E3 enhanced two-pass critic on the paper draft. "
            "Returns a structured 13-section review with scores and recommendations."
        ),
        parameters={
            "type": "object",
            "properties": {
                "draft": {"type": "string", "description": "The paper draft to review (LaTeX or plain text)"},
                "domain": {"type": "string", "description": "Research domain (auto, nlp, cv, rl, etc.)"},
            },
            "required": ["draft", "domain"],
        },
        execute=_review_with_e3,
    )


def _live_chunk_forwarder(session):
    """Build an on_chunk callable that forwards each E3 token to chat as
    `reviewer` stream output. Used by the single-call review entrypoints
    that aren't part of the parallel-batch path. Each call gets its own
    closure so even hypothetical concurrent invocations don't share state.
    """
    async def _on_chunk(chunk: str):
        await session.send_stream("reviewer", chunk)
    return _on_chunk


async def _run_e3_critic(session, text: str = "", domain: str = "auto", title: str = "") -> str:
    from services.agents.tools_e3 import run_e3_critic
    return await run_e3_critic(
        session, text=text, domain=domain, title=title,
        on_chunk=_live_chunk_forwarder(session),
    )


async def _review_with_e3(session, draft: str = "", domain: str = "auto") -> str:
    if not draft:
        draft = session.state.get("draft", "")
    if not draft:
        return "No draft available to review."

    from services.agents.tools_e3 import run_e3_critic
    review_text = await run_e3_critic(
        session, text=draft, domain=domain, title="Paper Draft",
        on_chunk=_live_chunk_forwarder(session),
    )
    session.state["review"] = review_text
    return review_text
