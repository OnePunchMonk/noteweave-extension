"""
ui/api_client.py
================
Thin HTTP client for the ResXiv FastAPI backend.

All Streamlit pages use this instead of making raw requests.
Handles token injection, error wrapping, and response parsing.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import requests


class APIClient:
    """Synchronous HTTP client for the ResXiv API."""

    def __init__(self, base_url: str = "http://localhost:8100", token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.token = token

    @property
    def _headers(self) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["X-API-Token"] = self.token
        return h

    # ─── Health ───────────────────────────────────────────────────────

    def health(self) -> Dict[str, Any]:
        return self._get("/health")

    # ─── Auth ─────────────────────────────────────────────────────────

    def token_info(self) -> Dict[str, Any]:
        return self._get("/auth/token/info")

    # ─── Runs ─────────────────────────────────────────────────────────

    def list_runs(self, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        return self._get("/runs", params={"limit": limit, "offset": offset})

    def get_run(self, run_id: str) -> Dict[str, Any]:
        return self._get(f"/runs/{run_id}")

    def create_run(self, brief: Dict[str, Any]) -> Dict[str, Any]:
        return self._post("/runs", json=brief)

    def continue_run(
        self, run_id: str, brief_override: Optional[str] = None
    ) -> Dict[str, Any]:
        body = {}
        if brief_override:
            body["brief_override"] = brief_override
        return self._post(f"/runs/{run_id}/continue", json=body)

    # ─── Stages ───────────────────────────────────────────────────────

    def list_stages(self, run_id: str) -> Dict[str, Any]:
        return self._get(f"/runs/{run_id}/stages")

    def get_stage(self, run_id: str, stage: str) -> Dict[str, Any]:
        return self._get(f"/runs/{run_id}/stages/{stage}")

    def get_stage_file(self, run_id: str, stage: str, filename: str) -> Dict[str, Any]:
        return self._get(f"/runs/{run_id}/stages/{stage}/{filename}")

    def get_brief(self, run_id: str) -> Dict[str, Any]:
        return self._get(f"/runs/{run_id}/brief")

    def get_pipeline_log(self, run_id: str) -> str:
        data = self._get(f"/runs/{run_id}/log")
        return data.get("log", "")

    # ─── Internal ─────────────────────────────────────────────────────

    def _get(self, path: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp = requests.get(url, headers=self._headers, params=params, timeout=30)
        return self._handle(resp)

    def _post(self, path: str, json: Dict[str, Any] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp = requests.post(url, headers=self._headers, json=json or {}, timeout=15)
        return self._handle(resp)

    @staticmethod
    def _handle(resp: requests.Response) -> Dict[str, Any]:
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise APIError(resp.status_code, detail)
        return resp.json()


class APIError(Exception):
    """Error from the ResXiv API."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"[{status_code}] {detail}")
