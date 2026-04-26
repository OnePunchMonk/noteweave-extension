"""
utils/compaction.py — Chat-history compaction.

When cumulative input tokens for a session cross a threshold (default 75%
of the model's context window), summarize all-but-the-last-2 turns into
a short paragraph and store it in session.state['history_summary'].

The agents' `_build_task_with_history` reads that summary, prepends it
to the chat-history block, and only includes the literal last 2 turns
verbatim. Net effect: the cached prefix stays small even after very
long conversations.

Compaction is fire-and-forget and idempotent — multiple triggers in the
same session re-summarize from the latest history (incorporating any
new turns) and overwrite the previous summary.
"""
from __future__ import annotations

import logging

from utils.llm_utils import SUMMARIZER_MODEL, llm_response

logger = logging.getLogger(__name__)


_SYSTEM_PROMPT = (
    "You are a context compactor. Given a chat transcript between a "
    "researcher (user) and an AI research assistant, produce a concise "
    "TL;DR (~150-300 words) capturing:\n"
    "- the user's research goal / scoping decisions (pill, depth, etc),\n"
    "- papers that were found / read / analyzed (titles only),\n"
    "- key conclusions or decisions reached,\n"
    "- any open questions the user still has.\n\n"
    "Write in past tense, third-person about the user. Do NOT echo "
    "individual messages verbatim. Skip greetings, identity questions, "
    "and small talk. Output the summary text only — no headings, no "
    "preamble, no bullet symbols beyond what fits naturally in prose."
)


def _format_turns_for_summarizer(turns: list[dict], max_chars_per: int = 1500) -> str:
    """Render turns as a flat transcript for the summarizer prompt."""
    lines = []
    for t in turns:
        role = t.get("role") or "user"
        content = (t.get("content") or "").strip()
        if not content:
            continue
        if len(content) > max_chars_per:
            content = content[: max_chars_per - 1] + "…"
        lines.append(f"[{role}]: {content}")
    return "\n\n".join(lines)


async def compact_history(
    session,
    *,
    keep_recent: int = 2,
) -> str | None:
    """Summarize all but the last `keep_recent` turns.

    Stores the summary on `session.state['history_summary']` and returns
    it. On any failure, returns None and leaves state untouched (the
    next compaction attempt will try again).
    """
    try:
        history = session.store.load_chat_history(max_turns=200)
    except Exception as e:
        logger.warning("compact_history: load_chat_history failed: %s", e)
        return None

    # Need at least keep_recent+2 turns to have anything worth summarizing.
    if len(history) <= keep_recent + 1:
        return None

    older = history[: -keep_recent] if keep_recent > 0 else history

    transcript = _format_turns_for_summarizer(older)
    if not transcript.strip():
        return None

    # Include any prior summary so successive compactions don't lose
    # the very-earliest context — the new summary subsumes the old one.
    prior_summary = (session.state.get("history_summary") or "").strip()
    if prior_summary:
        transcript = (
            f"[earlier summary]: {prior_summary}\n\n"
            f"[then the following exchanges happened]\n\n"
            f"{transcript}"
        )

    try:
        summary, _ = await llm_response(
            prompt=transcript,
            system=_SYSTEM_PROMPT,
            history=None,
            temperature=0.3,
            model=SUMMARIZER_MODEL,
        )
    except Exception as e:
        logger.warning("compact_history: LLM call failed: %s", e)
        return None

    summary = (summary or "").strip()
    if not summary:
        return None

    # Persist on the live session.state. The agent loop's
    # _build_task_with_history will pick it up on the next turn.
    session.state["history_summary"] = summary
    try:
        session.save_state()
    except Exception:
        pass

    logger.info(
        "compact_history: summarized %d older turn(s) into %d chars",
        len(older), len(summary),
    )
    return summary
