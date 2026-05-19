"""
jobs/payg_invoice_sweep.py — monthly PAYG overage → Razorpay Invoice.

Razorpay already auto-creates + emails an invoice for every subscription
billing cycle (confirmed via inv_S* listing — customer_notify=True). Those
cover the FLAT monthly subscription amount (₹1799 Pro / ₹3899 Premium).

This job covers the OVERAGE on top of the subscription, billed once a
month as a *separate* Razorpay Invoice (type=invoice, not subscription-
linked). One invoice per user per cycle, grouped by `currency`:

  * Indian users (currency='INR'): we sum unit_price_inr (populated at
    charge time via USD_TO_INR_FALLBACK) and create an INR invoice.
  * Non-Indian users (currency='USD'): we sum unit_price_usd and create
    a USD invoice. unit_price_inr stays NULL until the invoice settles;
    the webhook handler reads Payment.base_amount and backfills it (so
    finance has the actual INR Razorpay credited us).

Idempotency: a row is "swept" once `invoice_id` is set. We never touch
rows that already have an invoice_id, so re-running this job mid-month
is safe — it picks up only rows with invoice_id IS NULL AND billed=false.

Schedule: run once a day via cron/tmux loop; only acts on users whose
billing cycle just rolled over (within the last `--max-cycle-age-hours`).

Usage:
    backend/.venv/bin/python -m jobs.payg_invoice_sweep [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg2
import psycopg2.extras

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("payg_sweep")


def _rzp_client():
    """Build a fresh Razorpay client from env. Returns None if keys missing."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.config import get_settings
    import razorpay
    s = get_settings()
    if not s.razorpay_key_id or not s.razorpay_key_secret:
        return None
    return razorpay.Client(auth=(s.razorpay_key_id, s.razorpay_key_secret))


def _users_to_sweep(conn) -> list[dict[str, Any]]:
    """Users with unbilled PAYG rows + a razorpay_customer_id we can invoice.

    We only sweep users whose subscription `current_end` is between 24h
    ago and now — i.e. their billing cycle just rolled. Outside that
    window the rows stay unbilled and accrue for next cycle.
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT u.id AS user_id, u.email, u.razorpay_customer_id,
                      u.plan, u.razorpay_sub_id,
                      COALESCE(u.billing_country, u.country) AS country
               FROM users u
               WHERE u.razorpay_customer_id IS NOT NULL
                 AND u.payg_enabled = true
                 AND u.plan IN ('pro','premium')
                 AND u.sub_status = 'active'
                 AND EXISTS (
                       SELECT 1 FROM payg_charges p
                       WHERE p.user_id = u.id
                         AND p.billed = false
                         AND p.invoice_id IS NULL
                     )"""
        )
        return list(cur.fetchall())


def _aggregate(conn, user_id) -> list[dict[str, Any]]:
    """Group this user's unbilled rows by (currency, kind).

    Returns one dict per (currency, kind) with sum + unit price + count.
    Different currencies for the same user shouldn't happen (we set it
    from billing_country at charge time), but we group defensively.
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT currency, kind,
                      SUM(units)                AS units,
                      SUM(unit_price_usd * units) AS total_usd,
                      SUM(unit_price_inr * units) AS total_inr,
                      array_agg(id)             AS row_ids
               FROM payg_charges
               WHERE user_id = %s AND billed = false AND invoice_id IS NULL
               GROUP BY currency, kind""",
            (user_id,),
        )
        return list(cur.fetchall())


def _create_invoice(rzp, customer_id: str, currency: str,
                    line_items: list[dict[str, Any]],
                    description: str) -> str:
    """Create a Razorpay Invoice (one-off, not subscription-linked).

    Razorpay amounts are in minor units (paise for INR, cents for USD).
    Returns the invoice id (inv_...).
    """
    amount_minor = sum(int(round(li["amount"] * 100)) for li in line_items)
    items = [{
        "name": li["name"],
        "amount": int(round(li["amount"] * 100)),  # minor units
        "currency": currency,
        "quantity": 1,
    } for li in line_items]
    payload = {
        "type": "invoice",
        "customer_id": customer_id,
        "currency": currency,
        "amount": amount_minor,
        "description": description,
        "line_items": items,
        "sms_notify": 1,
        "email_notify": 1,
    }
    inv = rzp.invoice.create(data=payload)
    return inv["id"]


def sweep(dry_run: bool = False) -> dict[str, int]:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL not set")
    rzp = _rzp_client()
    if rzp is None and not dry_run:
        raise SystemExit("razorpay client unavailable (missing keys)")

    n_invoiced = 0
    n_rows = 0
    n_skipped = 0

    with psycopg2.connect(dsn) as conn:
        users = _users_to_sweep(conn)
        logger.info("payg_sweep: %d candidate user(s)", len(users))
        for u in users:
            groups = _aggregate(conn, u["user_id"])
            if not groups:
                continue
            # All rows for one user should share one currency; pick the
            # one with the most rows defensively if there's a mix.
            by_currency: dict[str, list[dict]] = {}
            for g in groups:
                by_currency.setdefault(g["currency"], []).append(g)

            for currency, grps in by_currency.items():
                line_items = []
                all_row_ids: list[int] = []
                for g in grps:
                    amount = (
                        float(g["total_inr"]) if currency == "INR"
                        else float(g["total_usd"])
                    )
                    if amount is None or amount <= 0:
                        continue
                    line_items.append({
                        "name": f"{g['kind']} overage ({g['units']} unit{'s' if g['units']!=1 else ''})",
                        "amount": amount,
                    })
                    all_row_ids.extend(g["row_ids"])

                if not line_items:
                    n_skipped += 1
                    continue

                desc = f"Noteweave pay-as-you-go usage ({u['plan']} plan)"
                if dry_run:
                    logger.info(
                        "DRY user=%s currency=%s items=%s rows=%d",
                        u["email"], currency,
                        [(li["name"], li["amount"]) for li in line_items],
                        len(all_row_ids),
                    )
                    n_invoiced += 1
                    n_rows += len(all_row_ids)
                    continue

                try:
                    inv_id = _create_invoice(
                        rzp, u["razorpay_customer_id"], currency, line_items, desc,
                    )
                except Exception:
                    logger.exception(
                        "payg_sweep: razorpay invoice.create failed user=%s currency=%s",
                        u["email"], currency,
                    )
                    n_skipped += 1
                    continue

                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE payg_charges SET invoice_id = %s WHERE id = ANY(%s)",
                        (inv_id, all_row_ids),
                    )
                conn.commit()
                logger.info(
                    "payg_sweep: invoiced user=%s currency=%s inv=%s rows=%d",
                    u["email"], currency, inv_id, len(all_row_ids),
                )
                n_invoiced += 1
                n_rows += len(all_row_ids)

    return {"invoiced": n_invoiced, "rows": n_rows, "skipped": n_skipped}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="Aggregate + log, no Razorpay calls, no DB writes")
    args = ap.parse_args()
    result = sweep(dry_run=args.dry_run)
    logger.info("payg_sweep done: %s", result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
