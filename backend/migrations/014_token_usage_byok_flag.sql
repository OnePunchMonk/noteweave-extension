-- 014_token_usage_byok_flag.sql
--
-- Add a `byok` boolean to token_usage so finance can answer "what
-- fraction of LLM spend was on the user's own keys vs ours?"
-- BYOK calls cost us $0; we still record token counts for the
-- user-facing usage dashboard, but reporting needs to know which
-- rows we paid for.
--
-- No backfill — old rows are NULL = unknown. New rows from the
-- patched record_llm_usage path always populate it.

ALTER TABLE token_usage
  ADD COLUMN IF NOT EXISTS byok boolean;

CREATE INDEX IF NOT EXISTS idx_token_usage_byok
  ON token_usage (byok, created_at DESC)
  WHERE byok IS NOT NULL;

COMMENT ON COLUMN token_usage.byok IS
  'true if this call was served by the user''s own provider key (BYOK active); false if served by our platform key; NULL for legacy rows.';
