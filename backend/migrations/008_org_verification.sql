-- Migration: Org-email verification for token-limit gating
--
-- Rules going forward:
--   * Default signup (any provider, any email)         -> 100k tokens, org_verified = false
--   * After user verifies an org-email code            -> 1M tokens, org_verified = true
--   * Existing users above 100k limit                  -> grandfathered: org_verified = true,
--                                                         tokens_limit unchanged
--
-- Columns:
--   claimed_org              : org name the user typed at signup (free text, kept for analytics)
--   org_verified             : true once they've verified an org email via code
--   org_email                : the work email they verified with (e.g. firstname@audria.tech)
--   org_verification_code    : 6-digit code (reuses email_code pattern)
--   org_verification_expires : 15-min TTL on the code
--
-- Idempotent: safe to re-run.

ALTER TABLE users ADD COLUMN IF NOT EXISTS claimed_org TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS org_verified BOOLEAN DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS org_email TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS org_verification_code TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS org_verification_expires TIMESTAMPTZ;

-- Backfill claimed_org from the existing `organization` text field so we keep
-- analytics signal without losing the user-typed value.
UPDATE users
SET claimed_org = organization
WHERE claimed_org IS NULL AND organization IS NOT NULL AND organization <> '';

-- Grandfather: any user already above the default 100k cap is treated as verified.
-- These are users we manually bumped (5M, 2M, max-int admins) — they keep their limits
-- AND skip the verification banner. tokens_limit is intentionally NOT touched.
UPDATE users
SET org_verified = TRUE
WHERE tokens_limit > 100000 AND org_verified = FALSE;

CREATE INDEX IF NOT EXISTS idx_users_org_verified ON users(org_verified);
