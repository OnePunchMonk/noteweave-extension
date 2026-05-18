-- 010_credits_billing.sql
-- New quota model: tokens + deep-analysis credits + Tavily web-search credits,
-- plus 14-day trial clock, training opt-out, Razorpay subscription state.
-- Fully additive — old code keeps reading tokens_used/tokens_limit unchanged.

BEGIN;

-- ── users: new counters + trial + opt-out + subscription ─────────────────
ALTER TABLE users
  ADD COLUMN IF NOT EXISTS analyses_used        integer     DEFAULT 0,
  ADD COLUMN IF NOT EXISTS analyses_limit       integer     DEFAULT 4,
  ADD COLUMN IF NOT EXISTS web_searches_used    integer     DEFAULT 0,
  ADD COLUMN IF NOT EXISTS web_searches_limit   integer     DEFAULT 10,
  ADD COLUMN IF NOT EXISTS trial_started_at     timestamptz,
  ADD COLUMN IF NOT EXISTS trial_ends_at        timestamptz,
  ADD COLUMN IF NOT EXISTS opt_out_training     boolean     DEFAULT false,
  ADD COLUMN IF NOT EXISTS payg_enabled         boolean     DEFAULT false,
  ADD COLUMN IF NOT EXISTS admin_override       boolean     DEFAULT false,
  ADD COLUMN IF NOT EXISTS razorpay_customer_id text,
  ADD COLUMN IF NOT EXISTS razorpay_sub_id      text,
  ADD COLUMN IF NOT EXISTS sub_status           text        DEFAULT 'none';
  -- sub_status ∈ {none, trialing, active, past_due, canceled}

-- ── Promote design partners + specific accounts BEFORE generic backfill,
--    so the free-downgrade pass skips them via admin_override = true.

-- Premium (4M tokens, 100 analyses, 1000 searches) — design partners + grants
UPDATE users SET
  plan               = 'premium',
  tokens_limit       = 4000000,
  analyses_limit     = 100,
  web_searches_limit = 1000,
  admin_override     = true,
  sub_status         = 'active'
WHERE email ILIKE '%@dognosis.tech'
   OR email ILIKE '%@heywavelength.com'
   OR email ILIKE '%@audria.tech'
   OR email IN (
     'shubhorup@gmail.com',
     'chandan@artpark.in',
     'aakash30jan@gmail.com'
   );

-- Pro (1.5M tokens, 40 analyses, 250 searches) — explicit grants
UPDATE users SET
  plan               = 'pro',
  tokens_limit       = 1500000,
  analyses_limit     = 40,
  web_searches_limit = 250,
  admin_override     = true,
  sub_status         = 'active'
WHERE email = 'divyajot.5005@gmail.com';

-- Internal team accounts — keep entitlements as-is, mark override so quota
-- gates and the downgrade pass never touch them. Legacy plan strings
-- (ultra_platinum/unlimited/team) stay; we just bump credit counters to
-- effectively infinite so the new gates can't trip.
UPDATE users SET
  analyses_limit     = 2147483647,
  web_searches_limit = 2147483647,
  admin_override     = true
WHERE email ILIKE '%yashwardhan%'
   OR email ILIKE '%paridhi%'
   OR email ILIKE '%sanyam%'
   OR email ILIKE '%aradhya%'
   OR email ILIKE '%jainritesh%'
   OR plan IN ('ultra_platinum', 'unlimited', 'team');

-- ── Generic free-tier downgrade: everyone NOT marked override drops to
--    standard free limits. This catches the manually-bumped 1M users
--    (Surgegrowth, IIT Delhi, Christ, Tübingen, Microsoft personal,
--    IIT Madras, TEST, mhimanshu, etc.) and the org-verified personal-mail
--    accounts (DevRev, etc.).
UPDATE users SET
  plan               = 'free',
  tokens_limit       = 200000,
  analyses_limit     = 4,
  web_searches_limit = 10
WHERE admin_override = false
  AND plan NOT IN ('pro', 'premium');

-- ── Trial clock: every free user (without override) gets a 14-day trial
--    starting now. Override users skip the trial entirely.
UPDATE users SET
  trial_started_at = COALESCE(trial_started_at, now()),
  trial_ends_at    = COALESCE(trial_ends_at,    now() + INTERVAL '14 days'),
  sub_status       = CASE WHEN sub_status = 'none' THEN 'trialing' ELSE sub_status END
WHERE plan = 'free'
  AND admin_override = false;

-- ── Index for trial-expiry sweeps (cron will downgrade expired trials) ──
CREATE INDEX IF NOT EXISTS idx_users_trial_ends
  ON users (trial_ends_at)
  WHERE sub_status = 'trialing';

CREATE INDEX IF NOT EXISTS idx_users_admin_override
  ON users (admin_override)
  WHERE admin_override = true;

-- ── billing_events: audit trail for Razorpay webhooks ───────────────────
CREATE TABLE IF NOT EXISTS billing_events (
  id           bigserial PRIMARY KEY,
  user_id      uuid REFERENCES users(id) ON DELETE CASCADE,
  event_type   text NOT NULL,           -- subscription.activated, payment.captured, ...
  razorpay_id  text,                    -- payment_id / subscription_id
  amount_inr   integer,                 -- paise (₹1 = 100)
  payload      jsonb,                   -- raw webhook body
  created_at   timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_billing_events_user ON billing_events (user_id, created_at DESC);

-- ── payg_charges: pay-as-you-go line items between subscription cycles ──
CREATE TABLE IF NOT EXISTS payg_charges (
  id             bigserial PRIMARY KEY,
  user_id        uuid REFERENCES users(id) ON DELETE CASCADE,
  kind           text NOT NULL,            -- 'analysis' | 'web_search' | 'extra_seat'
  units          integer NOT NULL,         -- how many units this row covers
  unit_price_inr integer NOT NULL,         -- paise per unit
  total_inr      integer NOT NULL,         -- units * unit_price_inr
  billed         boolean DEFAULT false,    -- flipped true once swept to Razorpay invoice
  created_at     timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_payg_unbilled ON payg_charges (user_id, billed) WHERE billed = false;

-- ── teams: drop UNIQUE on domain (anyone on Pro/Premium can create a team
--    regardless of their email domain; the old constraint blocked multiple
--    gmail-based teams)
ALTER TABLE teams DROP CONSTRAINT IF EXISTS teams_domain_key;
COMMENT ON TABLE teams IS 'Workspaces. Pro: 5 seats, Premium: 10. Overage = PAYG. No org-domain verification required (changed 2026-05-18).';

COMMIT;
