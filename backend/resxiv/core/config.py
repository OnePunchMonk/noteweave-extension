"""
core/config.py
==============
Unified configuration system for the entire pipeline.

Single source of truth:  config.yaml at project root.
Environment variables override YAML values.
All modules import AppConfig from here.

Design:
    - Dataclass hierarchy mirrors YAML structure
    - API keys resolved: env var → YAML → empty string
    - Provider/model configs are typed and swappable
    - No hardcoded keys in Python source
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import yaml


# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).parent.parent  # .../Baseline testing/
_DEFAULT_CONFIG = PROJECT_ROOT / "config.yaml"


# ---------------------------------------------------------------------------
# LLM Provider Config — one per provider
# ---------------------------------------------------------------------------

@dataclass
class LLMModelConfig:
    """Configuration for a single LLM provider/model pair."""
    provider: str = "gemini"
    model: str = "gemini-3.1-pro-preview"
    temperature: float = 0.0
    max_tokens: int = 32000
    max_context_tokens: int = 200000


# ---------------------------------------------------------------------------
# Stage-specific configs
# ---------------------------------------------------------------------------

@dataclass
class QueryGeneratorConfig:
    provider: str = "openai"
    model: str = "gpt-5.4-nano"
    temperature: float = 0.0
    max_tokens: int = 2048


@dataclass
class RerankerConfig:
    provider: str = "openai"
    model: str = "gpt-5.4-nano"
    temperature: float = 0.0
    max_tokens: int = 4096


@dataclass
class TieredRerankerConfig:
    stage1_model: str = "all-MiniLM-L6-v2"
    stage1_top_n: int = 40
    stage2_enabled: bool = True
    compare_against: str = "root_query"


@dataclass
class PaperSelectorConfig:
    provider: str = "openai"
    model: str = "gpt-5.4-nano"
    temperature: float = 0.0
    max_tokens: int = 4096
    min_papers: int = 3
    max_papers: int = 10


@dataclass
class FilterConfig:
    max_age_months: int = 36
    high_citation_threshold: int = 100
    require_abstract: bool = True
    require_open_access: bool = True
    language: str = "en"


@dataclass
class RetrievalConfig:
    results_per_query: int = 40
    top_n_after_rerank: int = 20


@dataclass
class SourcesConfig:
    semantic_scholar: bool = True
    arxiv: bool = False


@dataclass
class DownloadsConfig:
    base_dir: str = "downloads"
    download_pdf: bool = True
    pdf_timeout_sec: int = 60
    skip_if_cached: bool = True
    pdf_max_size_mb: float = 20.0


@dataclass
class AnalysisConfig:
    """Deep analysis configuration."""
    enabled: bool = True
    domain: str = "auto"
    output_format: str = "markdown"  # "markdown" | "text"
    # Primary model for deep analysis + taxonomy critique
    llm: LLMModelConfig = field(default_factory=lambda: LLMModelConfig(
        provider="gemini",
        model="gemini-3.1-pro-preview",
        temperature=0.0,
        max_tokens=32000,
        max_context_tokens=1000000,
    ))
    retry_max_attempts: int = 3
    retry_backoff_seconds: int = 2
    save_intermediate: bool = True
    output_dir: str = "outputs"


@dataclass
class RecommendationConfig:
    """Recommender configuration."""
    enabled: bool = True
    # Primary model for recommendation generation
    llm: LLMModelConfig = field(default_factory=lambda: LLMModelConfig(
        provider="gemini",
        model="gemini-3.1-pro-preview",
        temperature=0.1,
        max_tokens=200000,
        max_context_tokens=1000000,
    ))
    output_dir: str = "recommendations"
    # Progress tracking
    generate_progress_md: bool = True
    suggest_hyperparam_variations: bool = True


@dataclass
class ContinuationConfig:
    """Continuation engine configuration."""
    enabled: bool = True
    llm: LLMModelConfig = field(default_factory=lambda: LLMModelConfig(
        provider="gemini",
        model="gemini-3.1-pro-preview",
        temperature=0.2,
        max_tokens=32768,
        max_context_tokens=1000000,
    ))


@dataclass
class StorageConfig:
    """Run storage configuration."""
    runs_dir: str = "runs"
    search_results_dir: str = "search_results"


@dataclass
class APIConfig:
    """API server configuration."""
    host: str = "0.0.0.0"
    port: int = 8100
    debug: bool = False


@dataclass
class UIConfig:
    """Streamlit UI configuration."""
    port: int = 8501


@dataclass
class OutputConfig:
    results_dir: str = "search_results"
    pretty_json: bool = True


# ---------------------------------------------------------------------------
# API Keys — resolved at load time
# ---------------------------------------------------------------------------

@dataclass
class APIKeys:
    openai: str = ""
    anthropic: str = ""
    gemini: str = ""
    semantic_scholar: str = ""


# ---------------------------------------------------------------------------
# Top-level AppConfig
# ---------------------------------------------------------------------------

@dataclass
class AppConfig:
    """
    Top-level configuration for the entire pipeline.

    All modules receive this (or a sub-config extracted from it).
    Never construct sub-configs independently.
    """
    api_keys: APIKeys = field(default_factory=APIKeys)

    # Stage configs
    query_generator: QueryGeneratorConfig = field(default_factory=QueryGeneratorConfig)
    reranker: RerankerConfig = field(default_factory=RerankerConfig)
    tiered_reranker: TieredRerankerConfig = field(default_factory=TieredRerankerConfig)
    paper_selector: PaperSelectorConfig = field(default_factory=PaperSelectorConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    downloads: DownloadsConfig = field(default_factory=DownloadsConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    recommendation: RecommendationConfig = field(default_factory=RecommendationConfig)
    continuation: ContinuationConfig = field(default_factory=ContinuationConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    api: APIConfig = field(default_factory=APIConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    output: OutputConfig = field(default_factory=OutputConfig)

    # Convenience: the primary analysis model (shortcut)
    @property
    def primary_model(self) -> LLMModelConfig:
        return self.analysis.llm

    def get_api_key(self, provider: str) -> str:
        """Get API key for a provider."""
        mapping = {
            "openai": self.api_keys.openai,
            "anthropic": self.api_keys.anthropic,
            "gemini": self.api_keys.gemini,
            "semantic_scholar": self.api_keys.semantic_scholar,
        }
        return mapping.get(provider, "")


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def load_config(config_path: str | Path | None = None) -> AppConfig:
    """
    Load AppConfig from YAML file.

    Resolution order for API keys:
        1. Environment variable (OPENAI_API_KEY, ANTHROPIC_API_KEY, etc.)
        2. YAML file value
        3. Empty string

    Args:
        config_path: Path to config.yaml. Defaults to project root config.yaml.

    Returns:
        Populated AppConfig.
    """
    path = Path(config_path) if config_path else _DEFAULT_CONFIG
    if not path.exists():
        # If no config file, return defaults
        cfg = AppConfig()
        _resolve_api_keys(cfg, {})
        return cfg

    with open(path) as f:
        raw = yaml.safe_load(f) or {}

    cfg = AppConfig()

    # --- API Keys ---
    keys_raw = raw.get("api_keys", {})
    _resolve_api_keys(cfg, keys_raw)

    # --- Query Generator ---
    _load_section(cfg.query_generator, raw.get("query_generator", {}))

    # --- Reranker ---
    _load_section(cfg.reranker, raw.get("reranker", {}))

    # --- Tiered Reranker ---
    _load_section(cfg.tiered_reranker, raw.get("tiered_reranker", {}))

    # --- Paper Selector ---
    _load_section(cfg.paper_selector, raw.get("paper_selector", {}))

    # --- Filters ---
    _load_section(cfg.filters, raw.get("filters", {}))

    # --- Retrieval ---
    _load_section(cfg.retrieval, raw.get("retrieval", {}))

    # --- Sources ---
    _load_section(cfg.sources, raw.get("sources", {}))

    # --- Downloads ---
    _load_section(cfg.downloads, raw.get("downloads", {}))

    # --- Output ---
    _load_section(cfg.output, raw.get("output", {}))

    # --- Storage ---
    _load_section(cfg.storage, raw.get("storage", {}))

    # --- API ---
    _load_section(cfg.api, raw.get("api", {}))

    # --- UI ---
    _load_section(cfg.ui, raw.get("ui", {}))

    # --- Analysis (with nested LLM config) ---
    ana_raw = raw.get("analysis", {})
    _load_section(cfg.analysis, {k: v for k, v in ana_raw.items() if k != "llm"})
    if "llm" in ana_raw:
        _load_section(cfg.analysis.llm, ana_raw["llm"])

    # --- Recommendation (with nested LLM config) ---
    rec_raw = raw.get("recommendation", {})
    _load_section(cfg.recommendation, {k: v for k, v in rec_raw.items() if k != "llm"})
    if "llm" in rec_raw:
        _load_section(cfg.recommendation.llm, rec_raw["llm"])

    # --- Continuation (with nested LLM config) ---
    cont_raw = raw.get("continuation", {})
    _load_section(cfg.continuation, {k: v for k, v in cont_raw.items() if k != "llm"})
    if "llm" in cont_raw:
        _load_section(cfg.continuation.llm, cont_raw["llm"])

    return cfg


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resolve_api_keys(cfg: AppConfig, raw: dict) -> None:
    """Resolve API keys: env > yaml > empty."""
    cfg.api_keys.openai = os.environ.get("OPENAI_API_KEY", raw.get("openai", ""))
    cfg.api_keys.anthropic = os.environ.get("ANTHROPIC_API_KEY", raw.get("anthropic", ""))
    cfg.api_keys.gemini = os.environ.get("GEMINI_API_KEY", raw.get("gemini", ""))
    cfg.api_keys.semantic_scholar = os.environ.get(
        "SEMANTIC_SCHOLAR_API_KEY",
        raw.get("semantic_scholar", ""),
    )


def _load_section(target, raw: dict) -> None:
    """Load a raw dict into a dataclass, setting only known fields."""
    if not raw:
        return
    for key, value in raw.items():
        if hasattr(target, key):
            setattr(target, key, value)
