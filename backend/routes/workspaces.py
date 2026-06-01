"""
routes/workspaces.py — Workspace → Chat → Artifact CRUD.

Hierarchy:
  GET/POST /workspaces                  — list / create workspaces for current user
  GET/POST /workspaces/{id}/chats       — list / create chats inside a workspace
  PATCH    /workspaces/{id}/chats/{cid} — rename chat (title update)
  GET      /chats/{cid}/artifacts       — list artifacts for a chat
  GET      /chats/{cid}/artifacts/{slug}— fetch one artifact's content
"""
from __future__ import annotations

import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from routes._deps import require_auth

router = APIRouter(tags=["workspaces"])


async def _db():
    from core.database import get_pool
    return await get_pool()


# ── Workspaces ────────────────────────────────────────────────────────────────

@router.get("/workspaces")
async def list_workspaces(user: dict = Depends(require_auth)):
    pool = await _db()
    rows = await pool.fetch(
        """
        SELECT id, name, description, created_at, updated_at
        FROM workspaces
        WHERE user_id = $1
        ORDER BY updated_at DESC
        """,
        uuid.UUID(user["user_id"]),
    )
    return {"workspaces": [dict(r) for r in rows]}


class CreateWorkspaceRequest(BaseModel):
    name: str
    description: str | None = None


@router.post("/workspaces")
async def create_workspace(req: CreateWorkspaceRequest, user: dict = Depends(require_auth)):
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    pool = await _db()
    row = await pool.fetchrow(
        """
        INSERT INTO workspaces (user_id, name, description)
        VALUES ($1, $2, $3)
        RETURNING id, name, description, created_at, updated_at
        """,
        uuid.UUID(user["user_id"]),
        req.name.strip(),
        req.description,
    )
    return dict(row)


class RenameWorkspaceRequest(BaseModel):
    name: str


@router.patch("/workspaces/{workspace_id}")
async def rename_workspace(
    workspace_id: str,
    req: RenameWorkspaceRequest,
    user: dict = Depends(require_auth),
):
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    pool = await _db()
    row = await pool.fetchrow(
        """
        UPDATE workspaces SET name = $1, updated_at = now()
        WHERE id = $2 AND user_id = $3
        RETURNING id, name, description, updated_at
        """,
        req.name.strip(),
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return dict(row)


@router.delete("/workspaces/{workspace_id}")
async def delete_workspace(workspace_id: str, user: dict = Depends(require_auth)):
    pool = await _db()
    result = await pool.execute(
        "DELETE FROM workspaces WHERE id = $1 AND user_id = $2",
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Workspace not found")
    return {"ok": True}


# ── Chats ─────────────────────────────────────────────────────────────────────

@router.get("/workspaces/{workspace_id}/chats")
async def list_chats(workspace_id: str, user: dict = Depends(require_auth)):
    pool = await _db()
    # Verify ownership
    ws = await pool.fetchrow(
        "SELECT id FROM workspaces WHERE id = $1 AND user_id = $2",
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    rows = await pool.fetch(
        """
        SELECT id, session_id, title, created_at, updated_at
        FROM chats
        WHERE workspace_id = $1 AND user_id = $2
        ORDER BY updated_at DESC
        """,
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    return {"chats": [dict(r) for r in rows]}


class CreateChatRequest(BaseModel):
    title: str | None = None
    session_id: str | None = None   # set once WS connects


@router.post("/workspaces/{workspace_id}/chats")
async def create_chat(
    workspace_id: str,
    req: CreateChatRequest,
    user: dict = Depends(require_auth),
):
    pool = await _db()
    ws = await pool.fetchrow(
        "SELECT id FROM workspaces WHERE id = $1 AND user_id = $2",
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    row = await pool.fetchrow(
        """
        INSERT INTO chats (workspace_id, user_id, title, session_id)
        VALUES ($1, $2, $3, $4)
        RETURNING id, workspace_id, session_id, title, created_at, updated_at
        """,
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
        req.title,
        req.session_id,
    )
    return dict(row)


class UpdateChatRequest(BaseModel):
    title: str | None = None
    session_id: str | None = None


@router.patch("/workspaces/{workspace_id}/chats/{chat_id}")
async def update_chat(
    workspace_id: str,
    chat_id: str,
    req: UpdateChatRequest,
    user: dict = Depends(require_auth),
):
    pool = await _db()
    # Build SET clause dynamically
    sets, params = [], [uuid.UUID(chat_id), uuid.UUID(user["user_id"])]
    if req.title is not None:
        sets.append(f"title = ${len(params) + 1}")
        params.append(req.title)
    if req.session_id is not None:
        sets.append(f"session_id = ${len(params) + 1}")
        params.append(req.session_id)
    if not sets:
        raise HTTPException(status_code=400, detail="Nothing to update")
    sets.append("updated_at = now()")

    row = await pool.fetchrow(
        f"""
        UPDATE chats SET {', '.join(sets)}
        WHERE id = $1 AND user_id = $2
        RETURNING id, workspace_id, session_id, title, updated_at
        """,
        *params,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Chat not found")
    return dict(row)


@router.delete("/workspaces/{workspace_id}/chats/{chat_id}")
async def delete_chat(workspace_id: str, chat_id: str, user: dict = Depends(require_auth)):
    pool = await _db()
    result = await pool.execute(
        "DELETE FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id),
        uuid.UUID(user["user_id"]),
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"ok": True}


# ── Artifacts ─────────────────────────────────────────────────────────────────

@router.get("/chats/{chat_id}/artifacts")
async def list_artifacts(chat_id: str, user: dict = Depends(require_auth)):
    pool = await _db()
    # Verify chat belongs to user
    chat = await pool.fetchrow(
        "SELECT id FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id),
        uuid.UUID(user["user_id"]),
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    rows = await pool.fetch(
        """
        SELECT id, slug, title, artifact_type, file_size,
               length(text_content) AS content_length,
               created_at, updated_at
        FROM artifacts
        WHERE chat_id = $1
        ORDER BY created_at ASC
        """,
        uuid.UUID(chat_id),
    )
    return {"artifacts": [dict(r) for r in rows]}


@router.get("/chats/{chat_id}/artifacts/{slug}")
async def get_artifact(chat_id: str, slug: str, user: dict = Depends(require_auth)):
    pool = await _db()
    chat = await pool.fetchrow(
        "SELECT id FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id),
        uuid.UUID(user["user_id"]),
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    row = await pool.fetchrow(
        """
        SELECT id, slug, title, artifact_type, text_content,
               file_path, file_size, created_at, updated_at
        FROM artifacts
        WHERE chat_id = $1 AND slug = $2
        """,
        uuid.UUID(chat_id),
        slug,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return dict(row)


@router.delete("/chats/{chat_id}/artifacts/{slug}")
async def delete_artifact(chat_id: str, slug: str, user: dict = Depends(require_auth)):
    pool = await _db()
    chat = await pool.fetchrow(
        "SELECT id FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id), uuid.UUID(user["user_id"]),
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    await pool.execute(
        "DELETE FROM artifacts WHERE chat_id = $1 AND slug = $2",
        uuid.UUID(chat_id), slug,
    )
    return {"ok": True}


@router.get("/chats/{chat_id}/messages")
async def list_messages(chat_id: str, user: dict = Depends(require_auth)):
    """Return the full persisted transcript for a chat, ordered oldest-first."""
    pool = await _db()
    chat = await pool.fetchrow(
        "SELECT id FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id), uuid.UUID(user["user_id"]),
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    rows = await pool.fetch(
        """
        SELECT role, agent, content, metadata, created_at
        FROM messages
        WHERE chat_id = $1
        ORDER BY id ASC
        """,
        uuid.UUID(chat_id),
    )
    return {"messages": [dict(r) for r in rows]}


class UpsertArtifactRequest(BaseModel):
    slug: str
    title: str | None = None
    artifact_type: str = "markdown"
    text_content: str | None = None
    session_id: str | None = None


@router.put("/chats/{chat_id}/artifacts/{slug}")
async def upsert_artifact(
    chat_id: str,
    slug: str,
    req: UpsertArtifactRequest,
    user: dict = Depends(require_auth),
):
    """Create or update an artifact. Called by the webapp when it receives a
    write_file action from the backend agent."""
    pool = await _db()
    chat = await pool.fetchrow(
        "SELECT id, session_id FROM chats WHERE id = $1 AND user_id = $2",
        uuid.UUID(chat_id),
        uuid.UUID(user["user_id"]),
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    session_id = req.session_id or chat["session_id"]
    content_len = len(req.text_content) if req.text_content else None

    row = await pool.fetchrow(
        """
        INSERT INTO artifacts (chat_id, session_id, slug, title, artifact_type, text_content, file_size)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (session_id, slug)
        DO UPDATE SET
            title        = EXCLUDED.title,
            artifact_type = EXCLUDED.artifact_type,
            text_content = EXCLUDED.text_content,
            file_size    = EXCLUDED.file_size,
            updated_at   = now()
        RETURNING id, slug, title, artifact_type, created_at, updated_at
        """,
        uuid.UUID(chat_id),
        session_id,
        slug,
        req.title,
        req.artifact_type,
        req.text_content,
        content_len,
    )
    return dict(row)


# ── Lookup by session_id (used by backend pipeline to find chat for upsert) ───

@router.get("/workspaces/{workspace_id}/chats/search")
async def search_chats(
    workspace_id: str,
    q: str = "",
    limit: int = 20,
    user: dict = Depends(require_auth),
):
    """
    Full-text search over chat titles and message content within a workspace.
    Returns chats ranked by relevance, with a snippet of the matching message.
    Falls back to ILIKE prefix scan when the query is short (< 3 chars).
    """
    if not q.strip():
        return {"results": []}

    pool = await _db()
    ws = await pool.fetchrow(
        "SELECT id FROM workspaces WHERE id = $1 AND user_id = $2",
        uuid.UUID(workspace_id),
        uuid.UUID(user["user_id"]),
    )
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    uid = uuid.UUID(user["user_id"])
    wsid = uuid.UUID(workspace_id)

    if len(q.strip()) < 3:
        # Short query — simple ILIKE on title only
        rows = await pool.fetch(
            """
            SELECT id, session_id, title, updated_at, NULL::text AS snippet
            FROM chats
            WHERE workspace_id = $1 AND user_id = $2
              AND title ILIKE '%' || $3 || '%'
            ORDER BY updated_at DESC
            LIMIT $4
            """,
            wsid, uid, q.strip(), limit,
        )
    else:
        # Full-text: match on title OR message content, rank by ts_rank
        rows = await pool.fetch(
            """
            WITH ranked AS (
                -- Title hits
                SELECT c.id, c.session_id, c.title, c.updated_at,
                       NULL::text AS snippet,
                       ts_rank(to_tsvector('english', coalesce(c.title, '')),
                               plainto_tsquery('english', $3)) AS rank
                FROM chats c
                WHERE c.workspace_id = $1 AND c.user_id = $2
                  AND to_tsvector('english', coalesce(c.title, '')) @@ plainto_tsquery('english', $3)

                UNION ALL

                -- Message content hits — one row per chat (best snippet)
                SELECT DISTINCT ON (c.id)
                       c.id, c.session_id, c.title, c.updated_at,
                       ts_headline('english', m.content,
                                   plainto_tsquery('english', $3),
                                   'MaxWords=20, MinWords=8, ShortWord=3') AS snippet,
                       ts_rank(to_tsvector('english', m.content),
                               plainto_tsquery('english', $3)) AS rank
                FROM messages m
                JOIN chats c ON c.id = m.chat_id
                WHERE c.workspace_id = $1 AND c.user_id = $2
                  AND to_tsvector('english', m.content) @@ plainto_tsquery('english', $3)
                ORDER BY c.id, rank DESC
            )
            SELECT DISTINCT ON (id) id, session_id, title, updated_at, snippet
            FROM ranked
            ORDER BY id, rank DESC
            LIMIT $4
            """,
            wsid, uid, q.strip(), limit,
        )

    return {"results": [dict(r) for r in rows]}


@router.get("/sessions/{session_id}/chat")
async def get_chat_by_session(session_id: str, user: dict = Depends(require_auth)):
    """Return the chat row for a given backend session_id."""
    pool = await _db()
    row = await pool.fetchrow(
        """
        SELECT id, workspace_id, session_id, title, created_at, updated_at
        FROM chats
        WHERE session_id = $1 AND user_id = $2
        """,
        session_id,
        uuid.UUID(user["user_id"]),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Chat not found")
    return dict(row)
