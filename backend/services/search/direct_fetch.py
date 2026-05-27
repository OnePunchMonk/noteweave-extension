"""Server-side PDF fetcher for sources without Cloudflare/bot walls.

Used by `download_and_read` for OpenReview, ACL Anthology, CVF Open Access,
and FDA — all plain HTTPS endpoints that our EC2 can hit directly without
needing to round-trip through the client.

bioRxiv / medRxiv / PMC remain on the client-side `fetch_pdf` path because
they're behind Cloudflare and 403 our datacenter IP.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)

_TIMEOUT_S = 45.0
_MAX_BYTES = 30 * 1024 * 1024  # 30MB hard cap

# A polite UA — these sites don't bot-wall but identifying ourselves is
# the right thing to do, and aclanthology / openaccess won't block it.
_UA = "noteweave-bot/1.0 (+https://noteweave.io; mailto:hello@noteweave.io)"

_HEADERS = {
    "User-Agent": _UA,
    "Accept": "application/pdf,application/octet-stream,*/*;q=0.8",
    "Accept-Encoding": "identity",
}


async def fetch_pdf_bytes(urls: list[str]) -> tuple[bytes | None, str | None, list[dict]]:
    """Try each URL in order. Return (pdf_bytes, url_used, attempts).

    pdf_bytes is None and url_used is None when all candidates fail; the
    attempts list always carries the per-URL outcome so the caller can
    surface a useful error message.
    """
    attempts: list[dict] = []
    if not urls:
        return None, None, attempts
    async with httpx.AsyncClient(
        timeout=_TIMEOUT_S, headers=_HEADERS, follow_redirects=True
    ) as client:
        for url in urls:
            if not url or not isinstance(url, str):
                continue
            if not url.startswith("http://") and not url.startswith("https://"):
                attempts.append({"url": url, "status": "skip", "error": "non-HTTP URL"})
                continue
            try:
                resp = await client.get(url)
            except Exception as e:
                attempts.append({"url": url, "status": "error", "error": f"{type(e).__name__}: {e}"})
                continue
            if resp.status_code != 200:
                attempts.append({"url": url, "status": resp.status_code})
                continue
            body = resp.content
            if len(body) > _MAX_BYTES:
                attempts.append({"url": url, "status": resp.status_code,
                                 "error": f"too large ({len(body)} bytes)"})
                continue
            if not body.startswith(b"%PDF"):
                ct = resp.headers.get("content-type", "")
                attempts.append({"url": url, "status": resp.status_code,
                                 "error": f"non-PDF response (content-type={ct}, size={len(body)})"})
                continue
            return body, str(resp.url), attempts
    return None, None, attempts


def is_server_fetchable(source: str | None, url: str | None) -> bool:
    """Sources where our EC2 can fetch directly (no Cloudflare wall)."""
    s = (source or "").lower()
    if s in {"openreview", "anthology", "cvf", "fda"}:
        return True
    u = (url or "").lower()
    return (
        "openreview.net" in u
        or "aclanthology.org" in u
        or "openaccess.thecvf.com" in u
        or "ecva.net" in u
        or "accessdata.fda.gov" in u
    )
