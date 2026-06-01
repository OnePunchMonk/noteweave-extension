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
    model_override: str | None = None,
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
        # Build config override when a specific model was requested so the
        # E3 analyzer uses the same model the calling agent was overridden to
        # (e.g. when exploration runs on claude-opus-4-7, deep_analysis should
        # too, not fall back to the config.yaml default gpt-5.4).
        model_cfg: dict | None = None
        if model_override:
            provider = "anthropic" if model_override.lower().startswith("claude") else "openai"
            model_cfg = {
                "provider": provider,
                "primary_model": model_override,
                "models": {provider: {"model": model_override}},
            }
        result = await loop.run_in_executor(
            None,
            lambda: _ctx.run(
                analyze_paper, paper_json,
                config=model_cfg,
                domain=domain,
                persona_override=persona_override,
                pass2_on_chunk=_on_pass2_chunk,
            ),
        )

        review_text = _format_review(result)
        # Linkify paper mentions: scan the review for titles of papers
        # already in this session's found_papers / paper_records and
        # inject `(arxiv:<id>)` tokens so the FE auto-linker turns them
        # into clickable pills. Idempotent — doesn't double-link.
        try:
            from utils.paper_linkify import linkify_paper_mentions
            sources: list[dict] = []
            for key in ("found_papers", "paper_records", "papers"):
                v = session.state.get(key) if hasattr(session, "state") else None
                if isinstance(v, list):
                    sources.extend(v)
            if sources:
                review_text = linkify_paper_mentions(review_text, sources)
        except Exception as e:
            logger.warning("linkify failed (%s); returning raw review", e)
        # Meter the deep-analysis credit. One successful E3 run = one
        # analysis credit. Sync increment; safe to call from this
        # executor thread (uses its own psycopg2 connection).
        try:
            from services.llm.usage import get_active_user_id
            from core.quota import increment_analyses_sync
            _uid = get_active_user_id()
            if _uid:
                increment_analyses_sync(_uid)
        except Exception:
            logger.warning("analyses-credit increment failed", exc_info=True)
        return review_text

    except ImportError as e:
        # E3 module not importable — surface as a hard error rather than
        # falling back to an inline prompt. The experiments_critic.py
        # prompt is the only source of truth for deep analysis output;
        # a side-channel fallback prompt would reintroduce scoring text
        # the user explicitly removed.
        logger.error("E3 critic not available: %s", e)
        return f"Error: deep analysis unavailable (E3 import failed: {e})."

    except Exception as e:
        # If cancellation surfaced here (raised from _on_pass2_chunk), don't
        # treat it as a real failure — the user pressed Stop.
        if session.store.is_cancelled() or "cancelled by user" in str(e).lower():
            logger.info("E3 review cancelled by user")
            return "Analysis stopped."
        logger.exception("E3 review failed")
        return f"Error: deep analysis failed ({type(e).__name__}: {e})."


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
    """Format E3 review result into readable text.

    The user's edits to experiments_critic.py removed the scoring rubric
    (Score / Decision / Tier prediction). We mirror that here — return
    ONLY the LLM's critique body, no synthesis-header preamble. The
    previous version prepended **Signal Quality / Production Viability /
    Recommendation / Top Hidden Limitation** lines extracted from the
    LLM output via regex; those re-introduced the scoring we just told
    the prompt to drop, leaking through the code path even when the
    prompt stayed clean.
    """
    critique = result.get("critique", "")
    if isinstance(critique, dict):
        review_text = critique.get("pass2_review", {}).get("text", "")
    else:
        review_text = critique
    return review_text or ""
