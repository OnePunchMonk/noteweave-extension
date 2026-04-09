"""
core/config.py — App-wide settings loaded from .env file.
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

    # JWT
    jwt_secret: str = "noteweave-dev-secret-change-in-prod"

    # Supabase
    supabase_url: str = ""
    supabase_key: str = ""

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Clerk
    clerk_secret_key: str = ""
    clerk_publishable_key: str = ""
    clerk_webhook_secret: str = ""

    # Embedding API
    embedding_api_url: str = "https://platforms.noteweave.io/embed"
    embedding_api_key: str = ""

    # Frontend URL (for OAuth callback redirects)
    frontend_url: str = "http://localhost:3000"

    # Backend mode
    noteweave_backend: str = "closesource"

    # Hypothesis agent
    use_extractor: bool = False

    # Server
    host: str = "0.0.0.0"
    port: int = 7432

    model_config = {"env_file": ".env", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()


def apply_env() -> None:
    """Push settings into os.environ so all modules pick them up."""
    s = get_settings()
    os.environ.setdefault("NOTEWEAVE_BACKEND", s.noteweave_backend)
    if s.anthropic_api_key:
        os.environ.setdefault("ANTHROPIC_API_KEY", s.anthropic_api_key)
    if s.openai_api_key:
        os.environ.setdefault("OPENAI_API_KEY", s.openai_api_key)
    if s.s2_api_key:
        os.environ.setdefault("S2_API_KEY", s.s2_api_key)
    if s.tavily_api_key:
        os.environ.setdefault("TAVILY_API_KEY", s.tavily_api_key)
