-- Migration: extension token TTL + cleanup index
-- Existing tokens get NULL expires_at (grandfathered in, never expire).
-- New tokens get created with NOW() + 90 days by the application layer.

ALTER TABLE ext_tokens ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;

-- Partial index to speed up the nightly sweep of expired rows.
CREATE INDEX IF NOT EXISTS idx_ext_tokens_expires_at
  ON ext_tokens(expires_at)
  WHERE expires_at IS NOT NULL;
