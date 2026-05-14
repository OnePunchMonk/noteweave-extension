-- Migration: BYOK (Bring Your Own Key) storage
--
-- Stores per-user, per-provider API keys that the backend uses INSTEAD of
-- its server env vars when the user has opted into BYOK. Keys are encrypted
-- at rest using AES-GCM with a per-user salt and a master key from the
-- NW_BYOK_MASTER_KEY env var.
--
-- Schema:
--   user_api_keys: one row per (user, provider). encrypted_key holds
--     nonce || ciphertext || gcm_tag (12 + N + 16 bytes). salt is a
--     per-user random 16 bytes used in HKDF to derive the AES key from
--     the master key. AAD on encryption is f"{user_id}:{provider}".
--
--   users.use_platform_keys: when true (default), backend ignores any
--     BYOK rows and uses server env keys. When false, backend reads
--     BYOK rows and surfaces a clear error if a needed provider key is
--     missing.
--
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS user_api_keys (
  user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider TEXT NOT NULL,                -- 'openai' | 'anthropic' | 's2'
  encrypted_key BYTEA NOT NULL,          -- nonce(12) || ciphertext || tag(16)
  salt BYTEA NOT NULL,                   -- 16 bytes, per-user (same salt across providers for one user)
  updated_at TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (user_id, provider)
);

CREATE INDEX IF NOT EXISTS idx_user_api_keys_user ON user_api_keys(user_id);

ALTER TABLE users
  ADD COLUMN IF NOT EXISTS use_platform_keys BOOLEAN DEFAULT TRUE;
