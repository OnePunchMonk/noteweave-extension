"""
agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents.

The E3 enhanced two-pass critic can be used to:
- Deeply analyze a downloaded paper (hypothesis stage)
- Review our own draft paper (reviewer stage)
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging

logger = logging.getLogger(__name__)


async def run_e3_critic(session, text: str = "", domain: str = "auto", title: str = "") -> str:
    """
    Run E3 enhanced two-pass critic on text content.

    Args:
        text: Paper/draft content (plain text or LaTeX)
        domain: Research domain hint (auto, nlp, cv, rl, etc.)
        title: Optional title for display

    Returns:
        Formatted review text
    """
    if not text:
        return "Error: No text provided to review."

    display_title = title or "document"
    await session.send_stream("reviewer", f"Running deep analysis on {display_title}...\n")

    try:
        from services.deep_analysis.analyzer import analyze_paper

        # Convert text to section dict (E3 expects {section_name: text})
        paper_json = _text_to_sections(text)

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            functools.partial(analyze_paper, paper_json, domain=domain),
        )

        review_text = _format_review(result)
        await session.send_stream("reviewer", review_text[:500] + "\n")
        return review_text

    except ImportError as e:
        logger.warning(f"E3 critic not available: {e}")
        return await _llm_fallback_review(session, text)

    except Exception as e:
        logger.exception("E3 review failed")
        return await _llm_fallback_review(session, text)


async def _llm_fallback_review(session, text: str) -> str:
    """Fallback: LLM-based review when E3 is unavailable."""
    from utils.llm_utils import llm_response

    await session.send_stream("reviewer", "Using LLM-based review (E3 fallback)...\n")

    review_prompt = f"""Review this research paper using NeurIPS conference standards.

Score each dimension 1-10:
- Novelty, Soundness, Clarity, Significance

Provide:
1. Summary of contributions
2. Strengths (bullet points)
3. Weaknesses (bullet points)
4. Missing evaluations
5. Sharpest flaw
6. Overall recommendation (accept/revise/reject)

Paper:
{text[:8000]}"""

    review_text, _ = await llm_response(review_prompt, "You are a critical NeurIPS reviewer.")
    return review_text


def _text_to_sections(text: str) -> dict:
    """Convert text to {section_name: text} dict for E3."""
    sections = {}
    current = "body"
    current_text = []

    for line in text.split("\n"):
        if line.strip().startswith("\\section{"):
            if current_text:
                sections[current] = "\n".join(current_text)
            current = line.strip().replace("\\section{", "").rstrip("}")
            current_text = []
        elif line.strip().startswith("## "):
            if current_text:
                sections[current] = "\n".join(current_text)
            current = line.strip().lstrip("# ").strip()
            current_text = []
        else:
            current_text.append(line)

    if current_text:
        sections[current] = "\n".join(current_text)

    return sections if sections else {"body": text}


def _format_review(result: dict) -> str:
    """Format E3 review result into readable text."""
    synthesis = result.get("synthesis", {})
    lines = ["## E3 Review\n"]

    if synthesis:
        lines.append(f"**Signal Quality:** {synthesis.get('signal_quality', 'N/A')}")
        lines.append(f"**Production Viability:** {synthesis.get('production_viability', 'N/A')}")
        lines.append(f"**Recommendation:** {synthesis.get('recommendation', 'N/A')}")
        top_flaw = synthesis.get("top_hidden_limitation", "")
        if top_flaw:
            lines.append(f"**Top Hidden Limitation:** {top_flaw}")
        lines.append("")

    critique = result.get("critique", "")
    if critique:
        lines.append(critique if isinstance(critique, str) else json.dumps(critique, indent=2))

    return "\n".join(lines)
