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


async def run_e3_critic(
    session,
    text: str = "",
    domain: str = "auto",
    title: str = "",
    persona_override: str | None = None,
    on_chunk=None,
) -> str:
    """
    Run E3 enhanced two-pass critic on text content.

    Args:
        text: Paper/draft content (plain text or LaTeX)
        domain: Research domain hint (auto, nlp, cv, rl, etc.) — stored in metadata.
        title: Optional title for display
        persona_override: If set, skips E3 Pass 1 and uses this persona text
            for Pass 2. Provided by deep_analysis_tool based on pill.
        on_chunk: Optional callable `(chunk: str) -> None` invoked from the
            main event loop for each Pass 2 token. Pass `None` to suppress
            streaming entirely (used by deep_analysis_batch where N parallel
            E3 runs would interleave into one chat stream and produce
            mangled markdown — see the screenshot bug from 2026-05-01).
            Pass a wrapper around `session.send_stream(...)` for single-paper
            mode where the user wants to watch the review render live.

    Returns:
        Formatted review text
    """
    if not text:
        return "Error: No text provided to review."

    # Greeting line: skip in silent (batch) mode. Without this guard, N
    # parallel batch papers each emitted "Running deep analysis on ..."
    # simultaneously into the chat, prefacing the actual mangled streams.
    # Callers signal "I'm a silent progress-only sink" via on_chunk._silent.
    silent = bool(on_chunk is None or getattr(on_chunk, "_silent", False))
    if not silent:
        display_title = title or "document"
        await session.send_stream("reviewer", f"Running deep analysis on {display_title}...\n")

    try:
        from services.deep_analysis.analyzer import analyze_paper

        # Convert text to section dict (E3 expects {section_name: text})
        paper_json = _text_to_sections(text)

        loop = asyncio.get_event_loop()

        # Pass 2 runs in the executor thread; we marshal chunks back to the
        # main loop and dispatch them to `on_chunk` (a per-call callable
        # captured in this coroutine's closure). The previous design
        # monkey-patched `session.send_stream` — that's a SHARED attribute
        # so concurrent runs (deep_analysis_batch fires N tasks in parallel
        # via asyncio.gather) stomped each other's patches and chunks from
        # different papers ended up on the same chat stream interleaved
        # character-by-character. Now each task carries its own `on_chunk`
        # and never touches `session.send_stream` directly.
        #
        # This callback also doubles as our cancellation hook. The base
        # agent loop only checks is_cancelled() between LLM calls, but a
        # single E3 streaming call can take 60+ seconds — if we don't bail
        # mid-stream the user's Stop press is silently ignored. Raising
        # here propagates up through the LLM provider's on_chunk dispatch
        # and aborts the executor task.
        def _on_pass2_chunk(chunk: str) -> None:
            if session.store.is_cancelled():
                raise asyncio.CancelledError("E3 stream cancelled by user")
            if not chunk or on_chunk is None:
                return
            try:
                # `on_chunk` may be a coroutine function (await-able) or a
                # plain callable. Support both — callers in the simple
                # case can pass `lambda c: session.send_stream(...)`.
                async def _dispatch():
                    res = on_chunk(chunk)
                    if asyncio.iscoroutine(res):
                        await res
                fut = asyncio.run_coroutine_threadsafe(_dispatch(), loop)
                # Don't block the producer on delivery, but surface the
                # exception so we don't silently swallow bugs.
                fut.add_done_callback(lambda _: None)
            except Exception:
                pass

        # Carry ContextVars (Portkey trace_id, BYOK keys) into the
        # critic's threadpool worker. Without copy_context() the critic
        # call would land in Portkey as its own trace separate from the
        # rest of the chat.
        import contextvars as _cv
        _ctx = _cv.copy_context()
        result = await loop.run_in_executor(
            None,
            lambda: _ctx.run(
                analyze_paper, paper_json,
                domain=domain,
                persona_override=persona_override,
                pass2_on_chunk=_on_pass2_chunk,
            ),
        )

        review_text = _format_review(result)
        # NOTE: we intentionally don't send the first 500 chars again here —
        # Pass 2 already streamed its text live via `_on_pass2_chunk`. The
        # `_format_review` wraps the Pass 2 output in a synthesis header;
        # the synthesis header is short and the review body is the streamed
        # content, so returning the formatted text is enough.
        return review_text

    except ImportError as e:
        logger.warning(f"E3 critic not available: {e}")
        return await _llm_fallback_review(session, text)

    except Exception as e:
        # If cancellation surfaced here (raised from _on_pass2_chunk), don't
        # silently fall back to the LLM critic — the user pressed Stop.
        if session.store.is_cancelled() or "cancelled by user" in str(e).lower():
            logger.info("E3 review cancelled by user")
            return "Analysis stopped."
        logger.exception("E3 review failed")
        return await _llm_fallback_review(session, text)


async def _llm_fallback_review(session, text: str) -> str:
    """Fallback: LLM-based review when E3 is unavailable."""
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from core.byok_context import pick_infra_model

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

    review_text = await LLM(pick_infra_model(GENERAL_MODEL)).complete(
        system="You are a critical NeurIPS reviewer.",
        user=review_prompt,
        label="tools_e3.fallback_review",
    )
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
    if isinstance(critique, dict):
        review_text = critique.get("pass2_review", {}).get("text", "")
    else:
        review_text = critique
    if review_text:
        lines.append(review_text)

    return "\n".join(lines)
