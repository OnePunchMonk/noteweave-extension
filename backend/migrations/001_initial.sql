-- NoteWeave Supabase schema
-- Run this in Supabase SQL Editor

CREATE TABLE IF NOT EXISTS users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  plan TEXT DEFAULT 'free',
  tokens_used INT DEFAULT 0,
  tokens_limit INT DEFAULT 100000,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS token_usage (
  id BIGSERIAL PRIMARY KEY,
  user_id UUID REFERENCES users(id),
  session_id TEXT NOT NULL,
  agent TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INT DEFAULT 0,
  output_tokens INT DEFAULT 0,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_token_usage_user ON token_usage(user_id);
CREATE INDEX IF NOT EXISTS idx_token_usage_session ON token_usage(session_id);

-- RPC to atomically increment tokens_used
CREATE OR REPLACE FUNCTION increment_tokens_used(uid UUID, amount INT)
RETURNS VOID AS $$
  UPDATE users SET tokens_used = tokens_used + amount WHERE id = uid;
$$ LANGUAGE sql;
