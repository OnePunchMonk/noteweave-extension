-- Track Razorpay's per-webhook event id so we can detect duplicate retries
-- after a signature mismatch. Without this column, a webhook signed with a
-- rotated/stale secret gets a 400 forever and Razorpay retries up to ~24x
-- over 72h. With it, the second (and Nth) retry of an event we've already
-- accepted returns 200 -> retry storm stops.
--
-- The header `x-razorpay-event-id` is not present in the JSON payload, so
-- this column captures it explicitly. Nullable + partial-unique because
-- some pre-existing rows (one-off payments via the verify-payment path)
-- never had an event id.

ALTER TABLE billing_events
    ADD COLUMN IF NOT EXISTS razorpay_event_id text;

CREATE UNIQUE INDEX IF NOT EXISTS billing_events_event_id_uniq
    ON billing_events (razorpay_event_id)
    WHERE razorpay_event_id IS NOT NULL;
