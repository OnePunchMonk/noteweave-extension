"""
core/geoip.py — Best-effort IP → country lookup.

Used at signup time to pre-fill `users.country` so /dashboard/billing
can route Indian users to Razorpay and everyone else to PayPal without
a per-request geolocation call.

Backend: ipapi.co's free endpoint. Free tier: 1k req/day, no API key.
At our launch volume that's plenty; if we cross it we'll swap to
MaxMind GeoLite2 (self-hosted) — same shape, just an in-memory lookup.

Properties:
  - **Best-effort.** Returns None on any failure (network, parse, rate
    limit). Caller must treat None as "unknown" → frontend treats
    NULL country as "show both payment options," which is also our
    fallback when the user is on a VPN.
  - **2-second hard cap.** Signup shouldn't stall on an external API.
  - **No third-party logging.** ipapi.co only sees the request IP +
    User-Agent. We don't send the user email or anything else.
  - **Cached at call sites,** not here. Each user is geo-checked once
    (at signup) and the result is persisted to users.country. We
    never re-resolve.
"""

from __future__ import annotations

import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# Trusted localhost loopbacks — common in dev. ipapi.co returns
# "Reserved" for these, which is a useless signal. Treat as unknown.
_LOCAL_IPS = {"127.0.0.1", "::1", "0.0.0.0", "localhost"}


async def lookup_country(ip: str) -> Optional[str]:
    """Returns ISO 3166-1 alpha-2 country code (e.g. 'IN', 'US') or None.

    Never raises — always returns Optional[str]. Logs failures at
    debug level since this is a best-effort hint, not authoritative.
    """
    if not ip or ip in _LOCAL_IPS:
        return None
    # Strip IPv6 zone identifiers and port info (X-Forwarded-For sometimes
    # includes them).
    ip = ip.split("%", 1)[0].split(":", 1)[0] if "." in ip else ip
    if not ip or ip in _LOCAL_IPS:
        return None

    url = f"https://ipapi.co/{ip}/country/"
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(url, headers={"User-Agent": "Noteweave-Backend/1.0"})
        if resp.status_code != 200:
            logger.debug("geoip: non-200 (%s) for ip=%s", resp.status_code, ip)
            return None
        # ipapi.co returns the bare 2-letter code as plain text.
        code = (resp.text or "").strip().upper()
        if len(code) == 2 and code.isalpha():
            return code
        logger.debug("geoip: unexpected body %r for ip=%s", code[:40], ip)
        return None
    except Exception as e:
        logger.debug("geoip: lookup failed for ip=%s: %s", ip, e)
        return None


def client_ip_from_request(request) -> Optional[str]:
    """Pull the most-likely-real client IP out of a FastAPI Request.

    Prefers `X-Forwarded-For` (set by our nginx in prod) over
    `request.client.host` (the raw socket peer — usually nginx itself).
    Picks the first IP in the X-F-F chain (the original client; nginx
    appends downstream proxies after).
    """
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return None


# Browser timezone → ISO-2 country mapping. Subset chosen for the regions
# most likely to sign up + most distinct in the timezone namespace. Used
# as a fallback hint when GeoIP returns nothing (localhost dev, VPN,
# corporate proxy stripping XFF). Imperfect but better than NULL.
#
# We intentionally don't try to enumerate every IANA TZ — most timezones
# in Asia/America/Europe map ambiguously and over-engineering the lookup
# trades one bug for another. Country override toggle is the canonical
# fix when this guess is wrong.
_TZ_TO_COUNTRY: dict[str, str] = {
    # India
    "Asia/Kolkata": "IN", "Asia/Calcutta": "IN",
    # Europe (any Europe/* TZ that's NOT clearly IN gets non-IN routing —
    # the specific country only matters if we ever ship per-EU pricing)
    "Europe/Amsterdam": "NL", "Europe/Berlin": "DE", "Europe/Paris": "FR",
    "Europe/London": "GB", "Europe/Madrid": "ES", "Europe/Rome": "IT",
    "Europe/Dublin": "IE", "Europe/Stockholm": "SE", "Europe/Oslo": "NO",
    "Europe/Copenhagen": "DK", "Europe/Helsinki": "FI", "Europe/Vienna": "AT",
    "Europe/Zurich": "CH", "Europe/Brussels": "BE", "Europe/Lisbon": "PT",
    "Europe/Athens": "GR", "Europe/Warsaw": "PL", "Europe/Prague": "CZ",
    # Americas
    "America/New_York": "US", "America/Chicago": "US", "America/Denver": "US",
    "America/Los_Angeles": "US", "America/Phoenix": "US", "America/Anchorage": "US",
    "America/Toronto": "CA", "America/Vancouver": "CA", "America/Montreal": "CA",
    "America/Mexico_City": "MX", "America/Sao_Paulo": "BR",
    # Asia-Pacific
    "Asia/Singapore": "SG", "Asia/Hong_Kong": "HK", "Asia/Tokyo": "JP",
    "Asia/Seoul": "KR", "Asia/Shanghai": "CN", "Asia/Bangkok": "TH",
    "Asia/Jakarta": "ID", "Asia/Manila": "PH", "Asia/Dubai": "AE",
    "Asia/Tel_Aviv": "IL", "Asia/Jerusalem": "IL",
    "Australia/Sydney": "AU", "Australia/Melbourne": "AU", "Australia/Perth": "AU",
    "Pacific/Auckland": "NZ",
    # Africa
    "Africa/Cairo": "EG", "Africa/Johannesburg": "ZA", "Africa/Lagos": "NG",
    "Africa/Nairobi": "KE",
}


def country_from_timezone(tz: Optional[str]) -> Optional[str]:
    """Map IANA timezone to ISO-2 country. NULL → NULL."""
    if not tz:
        return None
    return _TZ_TO_COUNTRY.get(tz)


async def detect_country(
    *, ip: Optional[str] = None, timezone: Optional[str] = None,
) -> Optional[str]:
    """Best-effort country detection. Tries GeoIP first, then falls back
    to a timezone-based guess for localhost / VPN / proxy-stripped cases.

    Either input may be None. Returns None when both fail.
    """
    if ip:
        c = await lookup_country(ip)
        if c:
            return c
    return country_from_timezone(timezone)
