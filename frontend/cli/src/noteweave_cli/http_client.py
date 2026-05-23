"""Thin HTTP client for non-WebSocket backend endpoints.

Matches the extension's REST surface (AgentClient.ts + ChatHost.ts):
  GET  /health
  GET  /api/byok
  POST /api/byok
  GET  /extension/latest    (for CLI we also probe /cli/latest first)
  POST /auth/verify-token   (in auth.py)
"""
from __future__ import annotations

from typing import Any, Optional

import httpx

from .auth import auth_headers


class HttpClient:
    def __init__(self, server_url: str, timeout: float = 15.0):
        self.server = server_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._client.close()

    # ── health ──
    def health(self) -> dict:
        try:
            r = self._client.get(f"{self.server}/health")
            if r.headers.get("content-type", "").startswith("application/json"):
                return r.json()
            return {"status": r.text.strip() or "ok"}
        except httpx.HTTPError as e:
            return {"status": "unreachable", "error": str(e)}

    # ── BYOK ──
    def get_byok(self) -> Optional[dict]:
        try:
            r = self._client.get(f"{self.server}/api/byok", headers=auth_headers())
            if r.status_code == 200:
                return r.json()
        except httpx.HTTPError:
            pass
        return None

    def set_byok(self, payload: dict) -> bool:
        try:
            r = self._client.post(
                f"{self.server}/api/byok",
                headers={**auth_headers(), "Content-Type": "application/json"},
                json=payload,
            )
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    # ── update check ──
    def latest_cli(self) -> Optional[dict]:
        """Try /cli/latest first (CLI-specific endpoint), fall back to None.
        We don't reuse /extension/latest because that returns VSIX install
        commands."""
        for path in ("/cli/latest",):
            try:
                r = self._client.get(f"{self.server}{path}")
                if r.status_code == 200:
                    return r.json()
            except httpx.HTTPError:
                continue
        return None
