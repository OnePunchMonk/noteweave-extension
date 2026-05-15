"""
core/disposable_emails.py — Disposable / throwaway email domain blocklist.

Source: github.com/disposable-email-domains/disposable-email-domains
(MIT-licensed community list of ~3500 domains. Updated on every backend startup;
refreshed weekly by `scripts/refresh_disposable_emails.sh` if added to cron.)

Why static-list, not API:
- Zero per-signup latency / cost / external dep on the signup hot path.
- Same accuracy as paid APIs for the common throwaway domains
  (mailinator, 10minutemail, guerrillamail, tempmail, etc.).
- New disposable domains do appear; weekly refresh catches them.

Also blocks the freemail-typed-as-org case (`me@gmail.com` claiming `gmail.com`
as their org) via `is_free_mail_domain()`.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Set

import httpx

logger = logging.getLogger(__name__)

# Local cache lives next to this module so tests + prod share the same path.
_CACHE_FILE = Path(__file__).parent / "_disposable_emails.cache"
_LIST_URL = (
    "https://raw.githubusercontent.com/disposable-email-domains/"
    "disposable-email-domains/main/disposable_email_blocklist.conf"
)

# Personal-email providers. A user signing up with one of these CAN'T use the
# same domain as their "org" — that's the whole point of requiring a work email
# for the 1M-token tier.
_FREE_MAIL_DOMAINS: Set[str] = {
    "gmail.com", "googlemail.com",
    "yahoo.com", "yahoo.co.uk", "yahoo.co.in", "ymail.com", "rocketmail.com",
    "outlook.com", "hotmail.com", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com",
    "aol.com", "aim.com",
    "protonmail.com", "proton.me", "pm.me",
    "zoho.com", "zohomail.com",
    "gmx.com", "gmx.us", "gmx.net",
    "fastmail.com", "fastmail.fm",
    "tutanota.com", "tuta.io",
    "yandex.com", "yandex.ru",
    "mail.com",
    "rediffmail.com",
}


def _load_from_cache() -> Set[str] | None:
    """Read the on-disk cache. Returns None if file missing or empty."""
    if not _CACHE_FILE.exists():
        return None
    try:
        text = _CACHE_FILE.read_text(encoding="utf-8")
        return {ln.strip().lower() for ln in text.splitlines() if ln.strip()}
    except Exception as e:
        logger.warning("disposable_emails: cache read failed: %s", e)
        return None


def _fetch_list() -> Set[str] | None:
    """Download the upstream blocklist. Returns None on network failure
    (caller falls back to cached copy)."""
    try:
        resp = httpx.get(_LIST_URL, timeout=10.0)
        resp.raise_for_status()
        domains = {ln.strip().lower() for ln in resp.text.splitlines() if ln.strip()}
        if not domains:
            logger.warning("disposable_emails: upstream returned empty list")
            return None
        try:
            _CACHE_FILE.write_text("\n".join(sorted(domains)), encoding="utf-8")
        except Exception as e:
            logger.warning("disposable_emails: cache write failed: %s", e)
        logger.info("disposable_emails: fetched %d domains from upstream", len(domains))
        return domains
    except Exception as e:
        logger.warning("disposable_emails: upstream fetch failed: %s", e)
        return None


@lru_cache(maxsize=1)
def _disposable_set() -> Set[str]:
    """Load the disposable-domain set once per process.

    Strategy:
      1. Try upstream (fresh data, weekly-ish refresh on every server restart).
      2. Fall back to on-disk cache from previous run.
      3. Fall back to a hardcoded minimal set so signup is still gated.
    """
    fresh = _fetch_list()
    if fresh:
        return fresh
    cached = _load_from_cache()
    if cached:
        logger.info("disposable_emails: using cached list (%d domains)", len(cached))
        return cached
    # Last-resort minimal set so the rule still bites the obvious throwaways
    # if both network and cache fail.
    logger.warning("disposable_emails: using hardcoded fallback set")
    return {
        "mailinator.com", "10minutemail.com", "guerrillamail.com",
        "tempmail.com", "throwawaymail.com", "yopmail.com",
        "trashmail.com", "sharklasers.com", "getnada.com",
        "temp-mail.org", "dispostable.com", "maildrop.cc",
    }


def _domain_of(email: str) -> str:
    """Return the lowercase domain portion of an email, or '' if malformed."""
    if not email or "@" not in email:
        return ""
    return email.rsplit("@", 1)[1].strip().lower()


def is_disposable_email(email: str) -> bool:
    """True if the email's domain appears in the disposable blocklist."""
    return _domain_of(email) in _disposable_set()


def is_free_mail_domain(domain_or_email: str) -> bool:
    """True if the domain is a personal-email provider (gmail, yahoo, etc.).

    Accepts either a bare domain (`gmail.com`) or a full email.
    """
    d = domain_or_email.strip().lower()
    if "@" in d:
        d = _domain_of(d)
    return d in _FREE_MAIL_DOMAINS


def refresh_blocklist() -> int:
    """Force a fresh fetch + cache write. Returns size of the new set.
    Safe to call from a cron / scheduled task."""
    _disposable_set.cache_clear()
    domains = _disposable_set()
    return len(domains)
