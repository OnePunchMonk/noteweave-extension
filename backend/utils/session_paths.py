"""
utils/session_paths.py — per-session path mapping for client-side .noteweave/ files.

Historically every agent wrote to fixed paths like `.noteweave/context_scoping.md`.
Two chats on the same workspace would overwrite each other → context mixing →
model reads the wrong brief on resume. Fix: every per-stage context file is now
scoped to its session_id at `.noteweave/sessions/<session_id>/...`.

The helpers here are a single chokepoint that:
  - Maps a logical path (`.noteweave/context_scoping.md`) to the session-scoped
    physical path the client should actually write.
  - On first reference of a session, migrates any existing global file into the
    session subfolder so a user who resumes an old chat doesn't lose its
    context.

What gets scoped:
  - .noteweave/context_*.md           (per-agent stage context)
  - .noteweave/instructions.md        (master experimental plan)
  - .noteweave/papers_found.md        (search result index)
  - .noteweave/execution_flow.md      (execution-agent state)
  - .noteweave/papers/<slug>/...      (per-paper PDF + analysis)
  - .noteweave/analysis.md            (parent index)

What is NOT scoped (intentionally shared across sessions):
  - .noteweave/memory.md              (user-pinned cross-session memory)
  - .noteweave/chats/<sid>.json       (already per-session by design)
  - any file the user themselves writes outside .noteweave/

Migration is best-effort and per-file: each call to ensure_session_path() will,
on first hit for that (session, file), check whether the global counterpart
exists and copy it into the session folder. We never delete the global file —
old chats can still reference it if needed.
"""
from __future__ import annotations

from typing import Iterable

# Paths under .noteweave/ that should be session-scoped. Order matters:
# longer prefixes first so `.noteweave/papers/<slug>/` matches before
# `.noteweave/papers_found.md`.
_SCOPED_PREFIXES: tuple[str, ...] = (
    ".noteweave/papers/",          # per-paper artifacts (pdf, analysis.md, metadata.json)
    ".noteweave/context_",         # per-agent stage context files
    ".noteweave/instructions.md",  # master plan
    ".noteweave/papers_found.md",  # search index
    ".noteweave/execution_flow.md",
    ".noteweave/analysis.md",      # legacy name — kept for back-compat
    ".noteweave/deep-analysis.md", # cross-paper synthesis (current name; was analysis.md)
)

# Paths that must stay GLOBAL (shared across all sessions on the workspace).
_NEVER_SCOPE: tuple[str, ...] = (
    ".noteweave/memory.md",         # cross-session user memory
    ".noteweave/chats/",            # already per-session
    ".noteweave/sessions/",         # don't double-prefix
)


def _normalize(logical_path: str) -> str:
    """Strip a leading `./` if present; preserve `.noteweave/` itself."""
    if logical_path.startswith("./"):
        return logical_path[2:]
    return logical_path


def is_scoped_path(logical_path: str) -> bool:
    """True if this path should be rewritten to a session-scoped location."""
    if not logical_path:
        return False
    p = _normalize(logical_path)
    if not p.startswith(".noteweave/"):
        return False
    # Don't double-prefix or scope explicitly-global paths.
    for never in _NEVER_SCOPE:
        if p.startswith(never):
            return False
    return any(p.startswith(prefix) for prefix in _SCOPED_PREFIXES)


def session_scoped_path(logical_path: str, session_id: str) -> str:
    """Rewrite `.noteweave/<rest>` → `.noteweave/sessions/<session_id>/<rest>`.

    No-op when the path isn't in the scope list, or when session_id is empty,
    or when the path is already inside .noteweave/sessions/ (defensive against
    double-prefix from layered callers).
    """
    if not session_id or not logical_path:
        return logical_path
    if not is_scoped_path(logical_path):
        return logical_path
    p = _normalize(logical_path)
    rest = p[len(".noteweave/"):]
    return f".noteweave/sessions/{session_id}/{rest}"


# In-process dedup so we only ask the client to migrate a given (session, file)
# pair once per worker lifetime. The actual migration is fire-and-forget — if
# the global file doesn't exist or the client can't read it, the new session
# just starts empty (which is fine).
_migrated: set[tuple[str, str]] = set()


def needs_migration_check(logical_path: str, session_id: str) -> bool:
    """True the first time we touch (session_id, logical_path); cached after.

    Caller is responsible for actually performing the migration (the path
    rewriter doesn't know how to ask the client to read/write files; only
    the agent layer does).
    """
    if not session_id or not logical_path:
        return False
    if not is_scoped_path(logical_path):
        return False
    key = (session_id, logical_path)
    if key in _migrated:
        return False
    _migrated.add(key)
    return True


def all_scoped_logical_paths_for_migration() -> Iterable[str]:
    """Enumerate the per-stage logical paths we want to migrate eagerly on
    session start. (Per-paper papers/<slug>/ paths are unbounded — those
    migrate lazily on first reference.)"""
    yield ".noteweave/context_scoping.md"
    yield ".noteweave/context_exploration.md"
    yield ".noteweave/context_orchestrator.md"
    yield ".noteweave/context_coding.md"
    yield ".noteweave/context_draft.md"
    yield ".noteweave/context_execution.md"
    yield ".noteweave/instructions.md"
    yield ".noteweave/papers_found.md"
    yield ".noteweave/execution_flow.md"
    yield ".noteweave/analysis.md"
    yield ".noteweave/deep-analysis.md"
