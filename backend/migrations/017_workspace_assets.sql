-- Migration 017: Workspace Assets
--
-- Assets are user-uploaded files (PDFs, docs, images, datasets) scoped to a
-- workspace. They are NOT artifacts (those are agent-produced). Assets are
-- things the user brings IN; artifacts are things the agent creates.
--
-- Safety: every uploaded PDF/doc goes through a prompt-injection scan before
-- being made available to agents. The scan result is stored so we never
-- re-scan the same content.
--
-- Storage: binary content stored in Postgres BYTEA for simplicity (max 50MB
-- enforced at the API layer). Large files can be migrated to S3 later by
-- replacing `content` with a `storage_key` column.

CREATE TABLE IF NOT EXISTS workspace_assets (
    id              BIGSERIAL PRIMARY KEY,
    workspace_id    UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    -- Display name shown in the sidebar (original filename, user can rename)
    name            TEXT NOT NULL,

    -- Category drives which section it appears in
    asset_type      TEXT NOT NULL CHECK (asset_type IN ('paper', 'dataset', 'image', 'doc', 'other')),

    -- MIME type as reported by browser + confirmed by server
    mime_type       TEXT NOT NULL,
    file_size       INTEGER NOT NULL,

    -- Binary content (≤ 50 MB enforced in route)
    content         BYTEA,

    -- Extracted text (for PDFs/docs — populated asynchronously after upload)
    extracted_text  TEXT,
    text_length     INTEGER,

    -- Safety scan result
    -- 'pending' → not yet scanned
    -- 'safe'    → passed, agent may read extracted_text
    -- 'blocked' → prompt injection detected, agent access denied
    -- 'skipped' → image/binary — no text to scan
    safety_status   TEXT NOT NULL DEFAULT 'pending'
                    CHECK (safety_status IN ('pending', 'safe', 'blocked', 'skipped')),
    safety_reason   TEXT,           -- populated when blocked
    safety_checked_at TIMESTAMPTZ,

    created_at      TIMESTAMPTZ DEFAULT now(),
    updated_at      TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_assets_workspace ON workspace_assets(workspace_id);
CREATE INDEX IF NOT EXISTS idx_assets_user      ON workspace_assets(user_id);
CREATE INDEX IF NOT EXISTS idx_assets_type      ON workspace_assets(workspace_id, asset_type);

-- Join table: which assets were referenced in a chat message
-- (so the agent knows which files to pull context from)
CREATE TABLE IF NOT EXISTS chat_asset_refs (
    chat_id     UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    asset_id    BIGINT NOT NULL REFERENCES workspace_assets(id) ON DELETE CASCADE,
    added_at    TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (chat_id, asset_id)
);

CREATE INDEX IF NOT EXISTS idx_chat_asset_refs_chat  ON chat_asset_refs(chat_id);
CREATE INDEX IF NOT EXISTS idx_chat_asset_refs_asset ON chat_asset_refs(asset_id);

DO $$ BEGIN
    CREATE TRIGGER trg_assets_updated
        BEFORE UPDATE ON workspace_assets
        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
