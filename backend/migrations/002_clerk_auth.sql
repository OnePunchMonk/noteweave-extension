-- Migration: Clerk auth + extension tokens
-- Run in Supabase SQL Editor

-- Drop old password-based auth
ALTER TABLE users DROP COLUMN IF EXISTS password_hash;

-- Add Clerk fields
ALTER TABLE users ADD COLUMN IF NOT EXISTS clerk_id TEXT UNIQUE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS name TEXT DEFAULT '';
ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url TEXT DEFAULT '';
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS organization TEXT DEFAULT '';

-- Extension tokens (used by VS Code extension + CLI)
CREATE TABLE IF NOT EXISTS ext_tokens (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID REFERENCES users(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL,
  name TEXT DEFAULT 'default',
  created_at TIMESTAMPTZ DEFAULT now(),
  last_used_at TIMESTAMPTZ,
  revoked BOOLEAN DEFAULT false
);
CREATE INDEX IF NOT EXISTS idx_ext_tokens_hash ON ext_tokens(token_hash);
CREATE INDEX IF NOT EXISTS idx_ext_tokens_user ON ext_tokens(user_id);
