"""
core/config.py — App-wide settings loaded from .env file.

Supports --local and --prod modes with different ports.
"""
from __future__ import annotations

import os
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # LLM keys
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    s2_api_key: str = ""
    tavily_api_key: str = ""
    gemini_api_key: str = ""

    # Portkey AI Gateway (optional observability). When set, OpenAI client
    # construction routes through api.portkey.ai/v1 so prompts, completions,
    # tool calls, tokens, latency, and cost surface in the Portkey dashboard.
    portkey_api_key: str = ""
    # Portkey organisation UUID — used to build deep-link URLs into the
    # dashboard. Found in the URL when you're logged in:
    #   https://app.portkey.ai/organisation/<this-uuid>/logs
    portkey_org_id: str = ""

    # JWT
    jwt_secret: str = "noteweave-dev-secret-change-in-prod"

    # BYOK master key — base64-encoded 32 bytes. Used to derive per-user
    # AES-GCM keys (via HKDF over a per-user salt) for encrypting stored
    # OpenAI/Anthropic/S2 keys at rest. If unset, a dev key is auto-generated
    # at import time and a warning is logged — DB rows encrypted with the
    # dev key won't be readable across restarts. Set this in prod.
    nw_byok_master_key: str = ""

    # PostgreSQL (replaces Supabase)
    database_url: str = "postgresql://noteweave:noteweave_pass_2024@localhost:5432/noteweave"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Google OAuth
    google_client_id: str = ""
    google_client_secret: str = ""

    # SMTP (for email verification)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_from: str = "noreply@noteweave.io"

    # Basic auth for browser access (docs/swagger)
    docs_user: str = ""
    docs_pass: str = ""

    # Frontend URL (for OAuth callback redirects)
    frontend_url: str = "http://localhost:3000"

    # Backend mode: "local" or "prod"
    mode: str = "local"

    # Hypothesis agent
    use_extractor: bool = False

    # Server
    host: str = "0.0.0.0"
    port: int = 7432  # overridden by mode: local=7432, prod=7433

    model_config = {"env_file": ".env", "extra": "ignore"}


# Port mapping per mode
MODE_PORTS = {
    "local": 7432,
    "prod": 7433,
}


@lru_cache
def get_settings() -> Settings:
    return Settings()


def apply_env() -> None:
    """Push settings into os.environ so all modules pick them up."""
    s = get_settings()
    if s.anthropic_api_key:
        os.environ.setdefault("ANTHROPIC_API_KEY", s.anthropic_api_key)
    if s.openai_api_key:
        os.environ.setdefault("OPENAI_API_KEY", s.openai_api_key)
    if s.s2_api_key:
        os.environ.setdefault("S2_API_KEY", s.s2_api_key)
    if s.tavily_api_key:
        os.environ.setdefault("TAVILY_API_KEY", s.tavily_api_key)
    if s.gemini_api_key:
        os.environ.setdefault("GEMINI_API_KEY", s.gemini_api_key)
    if s.portkey_api_key:
        os.environ.setdefault("PORTKEY_API_KEY", s.portkey_api_key)
    if s.portkey_org_id:
        os.environ.setdefault("PORTKEY_ORG_ID", s.portkey_org_id)
    # BYOK master key — byok_crypto.py reads it from os.environ, so we have to
    # forward the .env-loaded value here. Without this, the crypto module
    # generates an ephemeral dev key per process and stored BYOK rows become
    # undecryptable on every restart.
    if s.nw_byok_master_key:
        os.environ.setdefault("NW_BYOK_MASTER_KEY", s.nw_byok_master_key)
