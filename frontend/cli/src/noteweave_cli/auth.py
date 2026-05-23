from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import httpx

from . import config


def _token_path() -> Path:
    return config.config_dir() / "token"


def get_token() -> Optional[str]:
    env = os.environ.get("NOTEWEAVE_TOKEN")
    if env:
        return env.strip()
    p = _token_path()
    if not p.exists():
        return None
    try:
        return p.read_text("utf-8").strip() or None
    except OSError:
        return None


def store_token(token: str) -> None:
    p = _token_path()
    p.write_text(token.strip(), "utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def clear_token() -> None:
    p = _token_path()
    if p.exists():
        p.unlink()


def is_logged_in() -> bool:
    return bool(get_token())


def auth_headers() -> dict:
    t = get_token()
    return {"Authorization": f"Bearer {t}"} if t else {}


def verify_token(server: str, token: str, *, timeout: float = 10.0) -> Optional[dict]:
    """POST /auth/verify-token — returns user info dict, or None on failure."""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(
                f"{server.rstrip('/')}/auth/verify-token",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-NW-Platform": "cli",
                    "X-NW-Ext-Version": _cli_version(),
                },
            )
        if r.status_code != 200:
            return None
        data = r.json()
        if not data.get("valid"):
            return None
        return data
    except (httpx.HTTPError, ValueError):
        return None


def _cli_version() -> str:
    try:
        from . import __version__
        return __version__
    except ImportError:
        return "0.0.0"
