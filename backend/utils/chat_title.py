"""
utils/chat_title.py — Generate a short, human-readable chat title from the
first user-agent exchange.

Called once per session from RedisSession.send_done. Fire-and-forget: any
failure (LLM outage, empty history, DB glitch) silently no-ops so it can never
break the user-visible pipeline.

Design choices:
- Idempotent — reads runtime.title first; skips if already set.
- Uses the cheap GENERAL_MODEL (gpt-5.4). Titles are tiny prompts and we
  only do this once per session, so cost is ~0.0001 USD per chat.
- Runs off the hot path (invoked from send_done), so latency doesn't affect
  pipeline completion perceived time.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)


_MAX_TURNS = 6          # cap context we pass to the LLM (user + assistant + ...)
_MAX_CHARS_PER_TURN = 1200
_MAX_TITLE_LEN = 48

from services.agents.prompts.utils import CHAT_TITLE_SYSTEM_PROMPT as _SYSTEM_PROMPT


def _clean_title(raw: str) -> str:
    """Strip quotes, labels, and trailing punctuation from an LLM title."""
    s = (raw or "").strip()
    # Strip the [DIRECT:agent] routing marker that exploration/scoping direct
    # mode prepends to user messages. Without this strip, fallback titles
    # (and even some LLM-generated ones that quote the user verbatim) read
    # "[DIRECT:exploration] help me find…" — leaking internal jargon.
    s = re.sub(r"^\s*\[DIRECT:[^\]]+\]\s*", "", s, flags=re.IGNORECASE)
    # Strip leading label like "Title:" / "Chat:" that small models love to emit.
    s = re.sub(r"^(title|chat)\s*:\s*", "", s, flags=re.IGNORECASE)
    # Strip surrounding quotes (single, double, smart).
    s = s.strip(" \t\n\r\"'“”‘’`")
    # Flatten newlines.
    s = re.sub(r"\s+", " ", s)
    # Cap length
    if len(s) > _MAX_TITLE_LEN:
        s = s[: _MAX_TITLE_LEN - 1].rstrip() + "…"
    return s


def _fallback_title(history: list[dict]) -> str:
    """If the LLM call fails or returns junk, slice the first user message."""
    for turn in history:
        if turn.get("role") == "user":
            txt = (turn.get("content") or "").strip()
            if txt:
                return _clean_title(txt)[:_MAX_TITLE_LEN]
    return "New Chat"


async def generate_title_for_session(session) -> str | None:
    """Generate + persist a title on the session's runtime hash.

    Returns the title string on success, None if skipped (already set, no
    content, etc.). Safe to await multiple times — only the first successful
    call writes. Never raises.
    """
    try:
        existing = session.store.get_title()
    except Exception:
        existing = ""
    if existing:
        return None

    try:
        history = session.store.load_chat_history(max_turns=_MAX_TURNS)
    except Exception as e:
        logger.warning("chat_title: cannot load history: %s", e)
        return None
    if not history:
        return None

    # Build a compact representation of the exchange for the LLM prompt.
    lines = []
    for turn in history[: _MAX_TURNS]:
        role = turn.get("role", "")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        # Strip [DIRECT:agent] routing prefix from user messages so the
        # title model never sees it (or it'd echo it back verbatim).
        if role == "user":
            content = re.sub(r"^\s*\[DIRECT:[^\]]+\]\s*", "", content, flags=re.IGNORECASE)
            if not content:
                continue
        if len(content) > _MAX_CHARS_PER_TURN:
            content = content[:_MAX_CHARS_PER_TURN] + "…"
        prefix = "User" if role == "user" else "Assistant"
        lines.append(f"{prefix}: {content}")
    if not lines:
        return None
    transcript = "\n\n".join(lines)
    user_prompt = f"Conversation:\n\n{transcript}\n\nReturn only the title."

    # Best-effort LLM call. We don't want this to surface errors to the user.
    title = ""
    try:
        from services.llm.client import LLM
        from utils.llm_utils import GENERAL_MODEL

        raw = await LLM(GENERAL_MODEL, temperature=0.3).complete(
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            label="chat_title",
        )
        title = _clean_title(raw)
    except Exception as e:
        logger.warning("chat_title: LLM call failed: %s", e)

    if not title:
        title = _fallback_title(history)
    if not title:
        return None

    try:
        session.store.set_title(title)
    except Exception as e:
        logger.warning("chat_title: could not persist title: %s", e)
        return None

    # Publish over the session channel so connected webviews update live.
    try:
        await session.send({"type": "chat_title", "title": title})
    except Exception as e:
        logger.debug("chat_title: publish failed (non-fatal): %s", e)

    logger.info("chat_title: generated for session=%s title=%r", session.session_id, title)
    return title
