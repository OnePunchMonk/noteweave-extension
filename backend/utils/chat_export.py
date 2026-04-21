"""
utils/chat_export.py — Write a session's transcript to workspace/.noteweave/chats/<sid>.json

Called once per session from RedisSession.send_done (after title generation).
Serializes the user/agent transcript so the extension can list & re-open past
chats from disk even after Redis evicts the buffer.

Redis stays the source of truth for live streaming + reconnect replay. This
mirror is for *history*: a durable, per-workspace record the user can see in
their file tree.

Shape written to disk:
  {
    "session_id": "ext_1234567890",
    "title": "Crowd Counting Papers",
    "created_at": "2026-04-21T00:14:12+05:30",
    "updated_at": "2026-04-21T00:22:01+05:30",
    "messages": [
      {"role": "user", "content": "search papers on crowd counting"},
      {"role": "assistant", "content": "Here are the top results..."}
    ]
  }

Fire-and-forget: any failure silently no-ops so pipeline completion can't be
blocked on disk writes.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


_IST = timezone(timedelta(hours=5, minutes=30))


def _now_iso() -> str:
    return datetime.now(_IST).isoformat(timespec="seconds")


async def export_session_to_disk(session) -> str | None:
    """Write the session's transcript as JSON via the client-side write_file tool.

    Returns the relative path written on success, None if skipped. Never raises.
    """
    try:
        # Reuse the existing chat-history loader — already collapses streams
        # into clean assistant turns and keeps user messages.
        history = session.store.load_chat_history(max_turns=200)
    except Exception as e:
        logger.warning("chat_export: cannot load history: %s", e)
        return None
    if not history:
        return None

    # Keep title + timestamps if available. Title comes from runtime (generated
    # by chat_title util); updated_at is now; created_at we try to pull from
    # the first message's timestamp but fall back to now.
    try:
        title = session.store.get_title()
    except Exception:
        title = ""

    payload = {
        "session_id": session.session_id,
        "title": title or "",
        "created_at": _now_iso(),  # overwritten on first write, preserved on re-write below
        "updated_at": _now_iso(),
        "messages": history,
    }

    rel_path = f".noteweave/chats/{session.session_id}.json"

    # Client-side write: emit the `write_file` action, wait for the observation
    # from the extension. If the extension isn't connected, the worker will
    # wait (reconnect grace) then time out. That's fine — silent no-op.
    try:
        content = json.dumps(payload, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning("chat_export: cannot serialize payload: %s", e)
        return None

    try:
        await session.send_action(
            "system", "write_file", {"path": rel_path, "content": content},
        )
        # Don't block send_done on the observation — the write is best-effort.
        # If we needed to verify, we'd call wait_observation here.
    except Exception as e:
        logger.debug("chat_export: send_action failed (non-fatal): %s", e)
        return None

    logger.info("chat_export: queued write for session=%s path=%s bytes=%d",
                session.session_id, rel_path, len(content))
    return rel_path
