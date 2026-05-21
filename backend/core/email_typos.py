"""
core/email_typos.py — Catch obvious TLD typos before /auth/signup sends a
verification code into the void.

Pydantic's EmailStr accepts `foo@gmail.con` because `.con` parses as a valid
TLD-shaped string. We were silently sending verification codes to addresses
nobody owned (e.g. `mahitripathi966@gmail.con`), then users would hammer
resend-code until rate-limited and assume the product was broken.

Scope: only the obvious, high-confidence cases on common providers. No DNS
lookup, no Levenshtein on the whole TLD universe — that's a different
function. Returns either a corrected suggestion (so the API can echo
"Did you mean gmail.com?") or None.
"""
from __future__ import annotations

# Map of (provider_stem, typo_tld) -> correct_tld. Only the providers we've
# actually seen typos for in prod logs + the textbook .con / .cmo / .ocm
# fat-finger cases.
_TLD_TYPOS: dict[str, str] = {
    "con": "com",
    "cmo": "com",
    "comm": "com",
    "ocm": "com",
    "vom": "com",
    "xom": "com",
    "co": "com",
    "cm": "com",
}

# Providers where these TLD typos are unambiguous mistakes. We don't want to
# flag e.g. `foo@somerealdomain.co` (Colombia / startup TLD).
_TYPO_GUARDED_PROVIDERS = {
    "gmail",
    "yahoo",
    "hotmail",
    "outlook",
    "icloud",
    "live",
    "proton",
    "protonmail",
}


def suggest_email_correction(email: str) -> str | None:
    """Return a corrected email if `email` looks like an obvious TLD typo on
    a major provider, else None.

    Example: "foo@gmail.con" -> "foo@gmail.com"
    """
    if not email or "@" not in email:
        return None
    local, _, domain = email.rpartition("@")
    domain = domain.lower().strip()
    if "." not in domain:
        return None
    stem, _, tld = domain.rpartition(".")
    if stem not in _TYPO_GUARDED_PROVIDERS:
        return None
    fixed_tld = _TLD_TYPOS.get(tld)
    if not fixed_tld or fixed_tld == tld:
        return None
    return f"{local}@{stem}.{fixed_tld}"
