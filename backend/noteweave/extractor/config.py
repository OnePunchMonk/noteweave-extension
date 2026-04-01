"""
config.py — Configuration, API key loading, model settings.

All API keys and config are read from environment variables.
Source your .env file before running:  source .env && python noteweave_cli.py
"""

import os

# ─── Paths ───────────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOADS_DIR = os.path.join(BASE_DIR, "downloads")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
CONFIG_YAML = os.path.join(BASE_DIR, "config.yaml")  # optional override file (may not exist)

# ─── Defaults (overridden by env vars if set) ────────────────────────────────
VLLM_BASE_URL = os.environ.get("VLLM_BASE_URL", "http://localhost:8000/v1")
VLLM_OCR_MODEL = os.environ.get("VLLM_OCR_MODEL", "deepseek-ai/deepseek-vl2-small")
LLM_MODEL = os.environ.get("LLM_MODEL", "ollama/glm-4.7-flash:latest")
LLM_TEMPERATURE = float(os.environ.get("LLM_TEMPERATURE", "0.0"))
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "8192"))
OLLAMA_BASE = os.environ.get("OLLAMA_HOST", "http://localhost:11434")


def load_api_keys() -> dict:
    """Read API keys from environment variables. Returns dict of found keys."""
    keys = {}
    for name in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "MISTRAL_API_KEY", "S2_API_KEY"):
        val = os.environ.get(name)
        if val:
            keys[name] = val

    print(f"[config] LLM model: {LLM_MODEL} | Ollama: {OLLAMA_BASE}")
    return keys


def ensure_dirs():
    """Create downloads/ and output/ if they don't exist."""
    os.makedirs(DOWNLOADS_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
