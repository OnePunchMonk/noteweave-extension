-- 011_geo_and_oneoff_billing.sql
-- Adds two related capabilities:
--   (1) GeoIP-based payment-method routing — India sees Razorpay
--       subscriptions, non-India sees PayPal one-off. Country is
--       detected at signup via ipapi.co; user can override.
--   (2) One-off PayPal "pay for 30 days" flow — non-Indian users buy
--       a single month at a time. plan_expires_at + nightly downgrade
--       job runs the clock.
--
-- All additive. Old code keeps reading existing columns unchanged.

BEGIN;

ALTER TABLE users
  -- ISO 3166-1 alpha-2 (e.g. "IN", "US", "GB"). NULL when ipapi.co
  -- lookup failed or signup happened before this migration. NULL is
  -- treated as "show both payment options" by the frontend so we don't
  -- block anyone.
  ADD COLUMN IF NOT EXISTS country        char(2),
  -- User-chosen billing region. Defaults to `country` but the
  -- /dashboard/billing page exposes a toggle so e.g. an Indian user
  -- traveling abroad isn't forced onto PayPal forever. NULL falls
  -- through to country.
  ADD COLUMN IF NOT EXISTS billing_country char(2),
  -- When PayPal one-off pays, we set this to now() + 30d. Razorpay
  -- subscriptions don't use it (they have their own cycle clock via
  -- sub_status='active'). Nightly cron downgrades any user whose
  -- plan_expires_at has passed.
  ADD COLUMN IF NOT EXISTS plan_expires_at timestamptz;

-- Index for the nightly downgrade sweep (find users whose paid period
-- ended). Partial index keeps it tiny — most users are subscription
-- or free and have plan_expires_at = NULL.
CREATE INDEX IF NOT EXISTS idx_users_plan_expires_at
  ON users (plan_expires_at)
  WHERE plan_expires_at IS NOT NULL;

-- Mark billing_events with the payment_kind so the audit log is easy
-- to query — "show me all one-off PayPal payments this week."
ALTER TABLE billing_events
  ADD COLUMN IF NOT EXISTS payment_kind text;
-- payment_kind values: 'subscription' (recurring Razorpay), 'oneoff'
-- (one-off Razorpay / PayPal), 'webhook' (passthrough), NULL (legacy).

COMMIT;
