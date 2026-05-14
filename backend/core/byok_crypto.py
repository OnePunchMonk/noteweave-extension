"""
core/byok_crypto.py — Encrypt/decrypt user-supplied API keys at rest.

Scheme:
  master_key   = base64-decode(env NW_BYOK_MASTER_KEY)  (32 bytes)
  user_salt    = 16 random bytes, stored per-user in user_api_keys.salt
  derived_key  = HKDF-SHA256(master_key, salt=user_salt, info=b"nw-byok-v1", length=32)
  nonce        = 12 random bytes, prepended to ciphertext
  ciphertext   = AES-GCM(derived_key, nonce, plaintext, aad=f"{user_id}:{provider}")

  Stored BYTEA layout: nonce(12) || ciphertext || gcm_tag(16)

AAD binds each ciphertext to its (user, provider) row — swapping rows
across users in the DB will fail to decrypt.

Threat model: a DB dump alone is useless. DB dump + master env key
= all user keys readable. This is the inherent ceiling (we must be
able to decrypt to call OpenAI/Anthropic). Keep NW_BYOK_MASTER_KEY
out of source control and rotate via a key-rotation migration.
"""
from __future__ import annotations

import base64
import logging
import os
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger(__name__)

_NONCE_BYTES = 12
_SALT_BYTES = 16
_KEY_BYTES = 32
_INFO = b"nw-byok-v1"

_MASTER_KEY: bytes | None = None


def _load_master_key() -> bytes:
    """Return the 32-byte master key. Auto-generates an in-memory dev key
    if NW_BYOK_MASTER_KEY is unset (with a loud warning — restarts will
    invalidate any rows encrypted under the dev key)."""
    global _MASTER_KEY
    if _MASTER_KEY is not None:
        return _MASTER_KEY
    raw = os.environ.get("NW_BYOK_MASTER_KEY", "").strip()
    if raw:
        try:
            key = base64.b64decode(raw)
        except Exception as e:
            raise RuntimeError(
                f"NW_BYOK_MASTER_KEY is not valid base64: {e}"
            ) from e
        if len(key) != _KEY_BYTES:
            raise RuntimeError(
                f"NW_BYOK_MASTER_KEY must decode to {_KEY_BYTES} bytes, got {len(key)}"
            )
        _MASTER_KEY = key
    else:
        log.warning(
            "NW_BYOK_MASTER_KEY not set — generating an ephemeral dev key. "
            "BYOK rows encrypted now will be unreadable after restart. "
            "Set NW_BYOK_MASTER_KEY in .env for persistent BYOK."
        )
        _MASTER_KEY = secrets.token_bytes(_KEY_BYTES)
    return _MASTER_KEY


def generate_salt() -> bytes:
    return secrets.token_bytes(_SALT_BYTES)


def _derive(user_salt: bytes) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=_KEY_BYTES,
        salt=user_salt,
        info=_INFO,
    )
    return hkdf.derive(_load_master_key())


def encrypt(plaintext: str, user_salt: bytes, user_id: str, provider: str) -> bytes:
    """Encrypt a plaintext key for storage. Returns nonce||ciphertext||tag."""
    if not plaintext:
        raise ValueError("plaintext must be non-empty")
    derived = _derive(user_salt)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    aad = f"{user_id}:{provider}".encode()
    ct = AESGCM(derived).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return nonce + ct


def decrypt(blob: bytes, user_salt: bytes, user_id: str, provider: str) -> str:
    """Decrypt a stored blob. Raises on tampering/wrong-key/wrong-row."""
    if len(blob) < _NONCE_BYTES + 16:
        raise ValueError("ciphertext too short")
    nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    derived = _derive(user_salt)
    aad = f"{user_id}:{provider}".encode()
    pt = AESGCM(derived).decrypt(nonce, ct, aad)
    return pt.decode("utf-8")
