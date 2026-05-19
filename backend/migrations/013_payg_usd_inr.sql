-- 013_payg_usd_inr.sql
--
-- Rework payg_charges to store real currency amounts (not paise/cents) and
-- track which currency the user will be invoiced in.
--
-- Two billing currencies:
--   * 'INR' — Indian users; unit_price_inr populated at charge time using
--             USD_TO_INR_FALLBACK (refreshed quarterly in code).
--   * 'USD' — everyone else; unit_price_inr stays NULL until the invoice
--             settles and the webhook handler reads Razorpay's Payment
--             `base_amount` (the rate Razorpay actually used).
--
-- The old `unit_price_inr` + `total_inr` (integer paise) columns were
-- misleading — we kept stuffing USD cents into them. Drop after this.

ALTER TABLE payg_charges
  ADD COLUMN IF NOT EXISTS unit_price_usd NUMERIC(10,4),
  ADD COLUMN IF NOT EXISTS unit_price_inr_new NUMERIC(10,2),
  ADD COLUMN IF NOT EXISTS currency        TEXT NOT NULL DEFAULT 'USD',
  ADD COLUMN IF NOT EXISTS invoice_id      TEXT,
  ADD COLUMN IF NOT EXISTS settled_at      TIMESTAMPTZ;

-- Old integer paise columns are now legacy. Drop them; nothing has shipped
-- against them yet beyond the in-progress code we're rewriting.
ALTER TABLE payg_charges DROP COLUMN IF EXISTS unit_price_inr;
ALTER TABLE payg_charges DROP COLUMN IF EXISTS total_inr;

ALTER TABLE payg_charges RENAME COLUMN unit_price_inr_new TO unit_price_inr;

ALTER TABLE payg_charges
  ADD CONSTRAINT payg_currency_check CHECK (currency IN ('USD','INR'));

CREATE INDEX IF NOT EXISTS idx_payg_invoice ON payg_charges (invoice_id) WHERE invoice_id IS NOT NULL;

COMMENT ON COLUMN payg_charges.unit_price_usd IS 'USD price per unit at charge time (e.g. 0.2500).';
COMMENT ON COLUMN payg_charges.unit_price_inr IS 'INR price per unit. For INR users: set at charge time via fallback rate. For USD users: backfilled from Razorpay Payment.base_amount when invoice.paid fires.';
COMMENT ON COLUMN payg_charges.currency       IS 'Invoicing currency for this row. Drives which Razorpay Invoice the sweep job groups it into.';
