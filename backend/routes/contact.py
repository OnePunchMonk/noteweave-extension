"""
routes/contact.py — Marketing-site contact form handler.

POSTs from the static main_webapp contact form land here. We forward the
submission to contact@resxiv.com with Reply-To set to the visitor's address,
so hitting Reply in the inbox replies to them directly.
"""
from __future__ import annotations

import logging
import re
import smtplib
import time
from email.message import EmailMessage
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from core.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter()

CONTACT_INBOX = "contact@resxiv.com"

# Lightweight in-memory rate limit: max 5 submissions per IP per 10 minutes.
# Resets on backend restart, which is fine — this is a marketing form, not auth.
_RATE_WINDOW_SEC = 600
_RATE_MAX = 5
_rate_state: dict[str, list[float]] = {}
_rate_lock = Lock()


class ContactPayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    query_type: str = Field(default="", max_length=120, alias="queryType")
    message: str = Field(min_length=1, max_length=5000)
    # Honeypot — bots fill every field; humans don't see this one.
    website: str = Field(default="", max_length=200)

    model_config = {"populate_by_name": True}


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_limited(ip: str) -> bool:
    now = time.time()
    with _rate_lock:
        bucket = [t for t in _rate_state.get(ip, []) if now - t < _RATE_WINDOW_SEC]
        if len(bucket) >= _RATE_MAX:
            _rate_state[ip] = bucket
            return True
        bucket.append(now)
        _rate_state[ip] = bucket
        return False


_CTRL_CHARS = re.compile(r"[\r\n]+")


def _sanitize_header(value: str) -> str:
    # Strip CR/LF to prevent header injection via the subject line.
    return _CTRL_CHARS.sub(" ", value).strip()


@router.post("/contact")
def submit_contact(payload: ContactPayload, request: Request):
    if payload.website:
        # Honeypot tripped — pretend success, drop silently.
        logger.info("Contact honeypot tripped from %s", _client_ip(request))
        return {"ok": True}

    ip = _client_ip(request)
    if _rate_limited(ip):
        raise HTTPException(status_code=429, detail="Too many submissions, try again later.")

    s = get_settings()
    if not s.smtp_host or not s.smtp_user:
        logger.error("Contact form submitted but SMTP not configured")
        raise HTTPException(status_code=503, detail="Email service unavailable.")

    name = payload.name.strip()
    visitor_email = str(payload.email).strip()
    topic = _sanitize_header(payload.query_type) or "General"
    subject = _sanitize_header(f"[Noteweave Contact] {topic} — {name}")

    body = (
        f"New contact form submission from noteweave.io\n"
        f"\n"
        f"Name:    {name}\n"
        f"Email:   {visitor_email}\n"
        f"Topic:   {topic}\n"
        f"IP:      {ip}\n"
        f"\n"
        f"Message:\n"
        f"--------\n"
        f"{payload.message.strip()}\n"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s.smtp_user  # authenticated sender; Gmail rejects spoofed From
    msg["To"] = CONTACT_INBOX
    msg["Reply-To"] = f"{name} <{visitor_email}>"
    msg.set_content(body)

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as server:
            if s.smtp_port == 587:
                server.starttls()
            server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
    except Exception as e:
        logger.error("Contact form SMTP send failed: %s", e)
        raise HTTPException(status_code=502, detail="Could not deliver message, try again later.")

    logger.info("Contact form delivered to %s (from visitor %s)", CONTACT_INBOX, visitor_email)
    return {"ok": True}
