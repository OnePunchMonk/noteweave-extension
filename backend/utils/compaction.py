"""
utils/compaction.py — Chat-history compaction.

When the chat has more than KEEP_RECENT_TURNS user/assistant pairs, the
older portion is rolled into a structured summary (sections: user's
goal / decisions locked in / tools run / workspace state). The summary
is stored in `session.state['history_summary']` and the user's original
problem statement is pinned in `session.state['original_problem']`.

The agents read summary + last KEEP_RECENT_TURNS verbatim turns + the
pinned original problem + the user's CURRENT message. Older raw turns
never enter the prompt again once compacted.

Triggers on every pipeline turn (cheap when no compaction is needed —
the LLM call only fires when history exceeds the threshold).
"""
from __future__ import annotations

import logging

from utils.llm_utils import (
    BYOKInvalidKeyError,
    BYOKMissingKeyError,
    SUMMARIZER_MODEL,
)

logger = logging.getLogger(__name__)


from services.agents.prompts.utils import COMPACTION_SYSTEM_PROMPT as _SYSTEM_PROMPT


# Turn-count threshold. With 5 pairs kept verbatim, compaction fires on
# turn 6 onwards. Each "turn" is a user/assistant pair.
KEEP_RECENT_TURNS = 5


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


def _capture_original_problem(session, history: list[dict]) -> None:
    """One-time capture of the user's first non-trivial message.

    Pinned in session.state['original_problem'] so subsequent turns can
    re-anchor the model regardless of how much compaction has happened.
    Skipped once already captured. Filters out greetings / identity
    pings (heuristic: first non-trivial user message ≥ 30 chars).
    """
    if session.state.get("original_problem"):
        return
    for t in history:
        if t.get("role") != "user":
            continue
        text = (t.get("content") or "").strip()
        # Strip the [DIRECT:agent] routing prefix if present.
        if text.startswith("[DIRECT:"):
            close = text.find("]")
            if close != -1:
                text = text[close + 1 :].strip()
        if len(text) < 30:
            continue
        session.state["original_problem"] = text
        try:
            session.save_state()
        except Exception:
            pass
        return


async def compact_history(
    session,
    *,
    keep_recent: int = KEEP_RECENT_TURNS,
) -> str | None:
    """Summarize all but the last `keep_recent` turns into a structured
    handoff brief.

    Always captures the user's original problem (one-time) into
    `session.state['original_problem']`. Returns the summary string when
    one is produced, None when there's nothing to compact (history below
    threshold) or the LLM call failed.
    """
    try:
        history = session.store.load_chat_history(max_turns=200)
    except Exception as e:
        logger.warning("compact_history: load_chat_history failed: %s", e)
        return None

    _capture_original_problem(session, history)

    # Need at least keep_recent+1 turns to have anything worth summarizing.
    # (If we have exactly keep_recent, there's nothing older to compact.)
    if len(history) <= keep_recent:
        return None

    older = history[: -keep_recent] if keep_recent > 0 else history

    transcript = _format_turns_for_summarizer(older)
    if not transcript.strip():
        return None

    # Fold any prior summary into the input so successive compactions
    # don't lose the earliest context — the new summary subsumes the old.
    prior_summary = (session.state.get("history_summary") or "").strip()
    if prior_summary:
        transcript = (
            f"[Prior summary covering earlier turns]\n{prior_summary}\n\n"
            f"[Then the following exchanges happened]\n\n"
            f"{transcript}"
        )

    try:
        from services.llm.client import LLM
        from core.byok_context import pick_infra_model
        model = pick_infra_model(SUMMARIZER_MODEL)
        summary = await LLM(model, temperature=0.3).complete(
            system=_SYSTEM_PROMPT,
            user=transcript,
            label="compaction.summarize",
        )
    except (BYOKInvalidKeyError, BYOKMissingKeyError):
        # Let the BYOK-error path bubble up to the pipeline so the UI shows
        # the popup instead of silently aborting compaction.
        raise
    except Exception as e:
        logger.warning("compact_history: LLM call failed: %s", e)
        return None

    summary = (summary or "").strip()
    if not summary:
        return None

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
