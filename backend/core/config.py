"""
core/config.py — App-wide settings loaded from environment / .env file.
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
    tavily_api_key: str = ""  # used by dataset_picker for HuggingFace/Kaggle search

    # Backend mode fed into noteweave's llm.py
    noteweave_backend: str = "closesource"

    # Hypothesis agent — deep paper analysis
    # When True: downloads up to 3 open-access PDFs per search query and runs
    # the extractor (OCR + LLM analysis) before the idea is finalized.
    # Adds latency (~30-90s) but produces much richer related-work context.
    use_extractor: bool = False

    # Server
    host: str = "0.0.0.0"
    port: int = 7432

    model_config = {"env_file": ".env", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()


def apply_env() -> None:
    """Push settings into os.environ so noteweave modules pick them up."""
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
