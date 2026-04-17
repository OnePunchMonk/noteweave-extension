-- Migration: Google OAuth + email verification columns
--
-- These columns were added to core/database.py / routes/auth.py at some point
-- but never received a migration file. Running this on a DB that only has
-- 001 + 002 (or 003) applied will bring it in line with the code.
--
-- Idempotent: safe to re-run.

ALTER TABLE users ADD COLUMN IF NOT EXISTS google_id TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider TEXT DEFAULT 'email';
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_expires TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS users_google_id_key ON users(google_id);
CREATE INDEX IF NOT EXISTS idx_users_google_id ON users(google_id);
