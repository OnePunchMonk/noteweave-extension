-- 012_pricing_views.sql
-- Per-visit log of the marketing pricing page. Lets us debug GeoIP
-- routing complaints ("VPN'd user saw IN pricing") and see anonymous
-- visitor demand by country.
--
-- IP is collected (we already see it via nginx) — kept here in
-- structured form for SQL. Retention: 30 days via cron, otherwise this
-- table grows unbounded and we never look at rows older than that
-- anyway.

BEGIN;

CREATE TABLE IF NOT EXISTS pricing_views (
  id              bigserial PRIMARY KEY,
  ip              text,        -- IPv4/IPv6 string; nullable when XFF stripped
  country         char(2),     -- ipapi.co result, browser TZ fallback, or NULL
  country_source  text,        -- 'ipapi' | 'tz' | 'unknown' — debugging visibility
  user_agent      text,
  referrer        text,
  path            text NOT NULL DEFAULT '/pricing',
  created_at      timestamptz NOT NULL DEFAULT now()
);

-- Most queries are "what did people see in the last N hours" — newest-first.
CREATE INDEX IF NOT EXISTS idx_pricing_views_created_at
  ON pricing_views (created_at DESC);

-- For "did the geo detection misfire?" lookups by IP or country.
CREATE INDEX IF NOT EXISTS idx_pricing_views_country
  ON pricing_views (country, created_at DESC);

-- Retention: keep 30 days. Run by the same nightly tmux loop that does
-- /billing/admin/expire-paypal-plans, or any other cron. Truncation
-- query is intentionally not in this migration so we don't surprise
-- anyone reviewing the schema.

COMMIT;
