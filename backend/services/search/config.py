"""
search/config.py
================
Loads configuration for the search pipeline.

Backward-compatible bridge:
  - First tries to load from the unified core.config (config.yaml at project root).
  - Falls back to the legacy search/config.yaml if core isn't available.
  - All downstream modules import from here — never read YAMLs directly.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

import yaml


# ---------------------------------------------------------------------------
# Default config file path (same directory as this file)
# ---------------------------------------------------------------------------
_DEFAULT_CONFIG = Path(__file__).parent / "config.yaml"
_BASELINE_DIR = Path(__file__).resolve().parent.parent  # .../Baseline testing/


# ---------------------------------------------------------------------------
# Dataclasses — one per config section for easy swapping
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
class FilterConfig:
    max_age_months: int = 36
    high_citation_threshold: int = 100
    require_abstract: bool = True
    require_open_access: bool = True
    language: str = "en"


@dataclass
class RetrievalConfig:
    results_per_query: int = 20
    top_n_after_rerank: int = 10


@dataclass
class SourcesConfig:
    semantic_scholar: bool = True
    arxiv: bool = True


@dataclass
class OutputConfig:
    results_dir: str = "search_results"
    pretty_json: bool = True


@dataclass
class TieredRerankerConfig:
    stage1_model: str = "all-MiniLM-L6-v2"
    stage1_top_n: int = 30
    stage2_enabled: bool = True
    compare_against: str = "root_query"


@dataclass
class PaperSelectorConfig:
    provider: str = "openai"
    model: str = "gpt-5.4-nano"
    temperature: float = 0.0
    max_tokens: int = 4096
    min_papers: int = 1
    max_papers: int = 7


@dataclass
class DownloadsConfig:
    base_dir: str = "downloads"
    download_pdf: bool = True
    pdf_timeout_sec: int = 60
    skip_if_cached: bool = True
    pdf_max_size_mb: float = 20.0  # reject PDFs larger than this (slow on CPU)


@dataclass
class AnalysisConfig:
    enabled: bool = True
    config_path: str | None = None
    domain: str = "auto"


@dataclass
class RecommendationConfig:
    enabled: bool = True
    provider: str = "gemini"
    model: str = "gemini-3.1-pro-preview"
    temperature: float = 0.1
    max_tokens: int = 32768
    output_dir: str = "recommendations"
    # Progress tracking
    generate_progress_md: bool = True
    suggest_hyperparam_variations: bool = True


@dataclass
class SearchConfig:
    semantic_scholar_key: str = ""
    query_generator: QueryGeneratorConfig = field(default_factory=QueryGeneratorConfig)
    reranker: RerankerConfig = field(default_factory=RerankerConfig)
    tiered_reranker: TieredRerankerConfig = field(default_factory=TieredRerankerConfig)
    paper_selector: PaperSelectorConfig = field(default_factory=PaperSelectorConfig)
    downloads: DownloadsConfig = field(default_factory=DownloadsConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    recommendation: RecommendationConfig = field(default_factory=RecommendationConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    output: OutputConfig = field(default_factory=OutputConfig)

    # API keys — loaded from env or config; env takes priority
    openai_key: str = ""
    anthropic_key: str = ""
    gemini_key: str = ""


# ---------------------------------------------------------------------------
# Loader — tries unified core config first, falls back to legacy YAML
# ---------------------------------------------------------------------------

def load_config(config_path: str | Path | None = None) -> SearchConfig:
    """
    Load SearchConfig.

    Strategy:
        1. If core.config is available, build SearchConfig from AppConfig.
        2. Otherwise, fall back to legacy search/config.yaml parsing.

    Priority order for API keys:
        1. Environment variable  (OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY)
        2. core.config / benchmark1.config
        3. Default empty string
    """
    # ── Try unified core config ──
    if not config_path:
        try:
            if str(_BASELINE_DIR) not in sys.path:
                sys.path.insert(0, str(_BASELINE_DIR))
            from services.llm.config import load_config as _load_core
            app = _load_core()
            return _from_app_config(app)
        except Exception:
            pass  # Fall through to legacy loader

    # ── Legacy loader from search/config.yaml ──
    return _load_legacy(config_path)


def _from_app_config(app) -> SearchConfig:
    """Build a SearchConfig from the unified AppConfig."""
    cfg = SearchConfig()

    cfg.semantic_scholar_key = app.api_keys.semantic_scholar
    cfg.openai_key = app.api_keys.openai
    cfg.anthropic_key = app.api_keys.anthropic
    cfg.gemini_key = app.api_keys.gemini

    # Query generator
    cfg.query_generator = QueryGeneratorConfig(
        provider=app.query_generator.provider,
        model=app.query_generator.model,
        temperature=app.query_generator.temperature,
        max_tokens=app.query_generator.max_tokens,
    )

    # Reranker
    cfg.reranker = RerankerConfig(
        provider=app.reranker.provider,
        model=app.reranker.model,
        temperature=app.reranker.temperature,
        max_tokens=app.reranker.max_tokens,
    )

    # Tiered reranker
    cfg.tiered_reranker = TieredRerankerConfig(
        stage1_model=app.tiered_reranker.stage1_model,
        stage1_top_n=app.tiered_reranker.stage1_top_n,
        stage2_enabled=app.tiered_reranker.stage2_enabled,
        compare_against=app.tiered_reranker.compare_against,
    )

    # Paper selector
    cfg.paper_selector = PaperSelectorConfig(
        provider=app.paper_selector.provider,
        model=app.paper_selector.model,
        temperature=app.paper_selector.temperature,
        max_tokens=app.paper_selector.max_tokens,
        min_papers=app.paper_selector.min_papers,
        max_papers=app.paper_selector.max_papers,
    )

    # Filters
    cfg.filters = FilterConfig(
        max_age_months=app.filters.max_age_months,
        high_citation_threshold=app.filters.high_citation_threshold,
        require_abstract=app.filters.require_abstract,
        require_open_access=app.filters.require_open_access,
        language=app.filters.language,
    )

    # Retrieval
    cfg.retrieval = RetrievalConfig(
        results_per_query=app.retrieval.results_per_query,
        top_n_after_rerank=app.retrieval.top_n_after_rerank,
    )

    # Sources
    cfg.sources = SourcesConfig(
        semantic_scholar=app.sources.semantic_scholar,
        arxiv=app.sources.arxiv,
    )

    # Downloads
    cfg.downloads = DownloadsConfig(
        base_dir=app.downloads.base_dir,
        download_pdf=app.downloads.download_pdf,
        pdf_timeout_sec=app.downloads.pdf_timeout_sec,
        skip_if_cached=app.downloads.skip_if_cached,
        pdf_max_size_mb=app.downloads.pdf_max_size_mb,
    )

    # Analysis
    cfg.analysis = AnalysisConfig(
        enabled=app.analysis.enabled,
        domain=app.analysis.domain,
    )

    # Recommendation — now uses Gemini 3.1 Pro
    cfg.recommendation = RecommendationConfig(
        enabled=app.recommendation.enabled,
        provider=app.recommendation.llm.provider,
        model=app.recommendation.llm.model,
        temperature=app.recommendation.llm.temperature,
        max_tokens=app.recommendation.llm.max_tokens,
        output_dir=app.recommendation.output_dir,
        generate_progress_md=app.recommendation.generate_progress_md,
        suggest_hyperparam_variations=app.recommendation.suggest_hyperparam_variations,
    )

    # Output
    cfg.output = OutputConfig(
        results_dir=app.output.results_dir,
        pretty_json=app.output.pretty_json,
    )

    return cfg


def _load_legacy(config_path: str | Path | None = None) -> SearchConfig:
    """Legacy loader from search/config.yaml."""
    path = Path(config_path) if config_path else _DEFAULT_CONFIG
    if not path.exists():
        raise FileNotFoundError(f"Search config not found: {path}")

    with open(path) as f:
        raw = yaml.safe_load(f)

    cfg = SearchConfig()

    # --- S2 key ---
    cfg.semantic_scholar_key = raw.get("semantic_scholar_key", "")

    # --- query_generator ---
    qg = raw.get("query_generator", {})
    cfg.query_generator = QueryGeneratorConfig(
        provider=qg.get("provider", "openai"),
        model=qg.get("model", "gpt-5.4-nano"),
        temperature=float(qg.get("temperature", 0)),
        max_tokens=int(qg.get("max_tokens", 2048)),
    )

    # --- reranker ---
    rr = raw.get("reranker", {})
    cfg.reranker = RerankerConfig(
        provider=rr.get("provider", "openai"),
        model=rr.get("model", "gpt-5.4-nano"),
        temperature=float(rr.get("temperature", 0)),
        max_tokens=int(rr.get("max_tokens", 4096)),
    )

    # --- filters ---
    fi = raw.get("filters", {})
    cfg.filters = FilterConfig(
        max_age_months=int(fi.get("max_age_months", 36)),
        high_citation_threshold=int(fi.get("high_citation_threshold", 100)),
        require_abstract=bool(fi.get("require_abstract", True)),
        require_open_access=bool(fi.get("require_open_access", True)),
        language=fi.get("language", "en"),
    )

    # --- retrieval ---
    re_ = raw.get("retrieval", {})
    cfg.retrieval = RetrievalConfig(
        results_per_query=int(re_.get("results_per_query", 20)),
        top_n_after_rerank=int(re_.get("top_n_after_rerank", 10)),
    )

    # --- sources ---
    so = raw.get("sources", {})
    cfg.sources = SourcesConfig(
        semantic_scholar=bool(so.get("semantic_scholar", True)),
        arxiv=bool(so.get("arxiv", True)),
    )

    # --- output ---
    ou = raw.get("output", {})
    cfg.output = OutputConfig(
        results_dir=ou.get("results_dir", "search_results"),
        pretty_json=bool(ou.get("pretty_json", True)),
    )

    # --- tiered_reranker ---
    tr = raw.get("tiered_reranker", {})
    cfg.tiered_reranker = TieredRerankerConfig(
        stage1_model=tr.get("stage1_model", "all-MiniLM-L6-v2"),
        stage1_top_n=int(tr.get("stage1_top_n", 30)),
        stage2_enabled=bool(tr.get("stage2_enabled", True)),
        compare_against=tr.get("compare_against", "root_query"),
    )

    # --- paper_selector ---
    ps = raw.get("paper_selector", {})
    cfg.paper_selector = PaperSelectorConfig(
        provider=ps.get("provider", "openai"),
        model=ps.get("model", "gpt-5.4-nano"),
        temperature=float(ps.get("temperature", 0)),
        max_tokens=int(ps.get("max_tokens", 4096)),
        min_papers=int(ps.get("min_papers", 1)),
        max_papers=int(ps.get("max_papers", 7)),
    )

    # --- downloads ---
    dl = raw.get("downloads", {})
    cfg.downloads = DownloadsConfig(
        base_dir=dl.get("base_dir", "downloads"),
        download_pdf=bool(dl.get("download_pdf", True)),
        pdf_timeout_sec=int(dl.get("pdf_timeout_sec", 60)),
        skip_if_cached=bool(dl.get("skip_if_cached", True)),
    )

    # --- analysis ---
    an = raw.get("analysis", {})
    cfg.analysis = AnalysisConfig(
        enabled=bool(an.get("enabled", True)),
        config_path=an.get("config_path", None),
        domain=an.get("domain", "auto"),
    )

    # --- recommendation ---
    rec = raw.get("recommendation", {})
    cfg.recommendation = RecommendationConfig(
        enabled=bool(rec.get("enabled", True)),
        provider=rec.get("provider", "anthropic"),
        model=rec.get("model", "claude-haiku-4-5"),
        temperature=float(rec.get("temperature", 0.1)),
        max_tokens=int(rec.get("max_tokens", 16384)),
        output_dir=rec.get("output_dir", "recommendations"),
    )

    # --- API keys: env > benchmark1/config > blank ---
    cfg.openai_key = _resolve_key(
        env_var="OPENAI_API_KEY",
        benchmark_attr="OPENAI_KEY",
    )
    cfg.anthropic_key = _resolve_key(
        env_var="ANTHROPIC_API_KEY",
        benchmark_attr="ANTHROPIC_KEY",
    )
    cfg.gemini_key = _resolve_key(
        env_var="GEMINI_API_KEY",
        benchmark_attr="GEMINI_KEY",
    )

    return cfg


def _resolve_key(env_var: str, benchmark_attr: str) -> str:
    """Resolve API key: env var > core.config > benchmark1/config.py > empty string."""
    if os.environ.get(env_var):
        return os.environ[env_var]
    try:
        if str(_BASELINE_DIR) not in sys.path:
            sys.path.insert(0, str(_BASELINE_DIR))
        from services.llm.config import load_config as _lc
        _app = _lc()
        mapping = {
            "OPENAI_API_KEY": _app.api_keys.openai,
            "ANTHROPIC_API_KEY": _app.api_keys.anthropic,
            "GEMINI_API_KEY": _app.api_keys.gemini,
        }
        val = mapping.get(env_var, "")
        if val:
            return val
    except Exception:
        pass
    try:
        from benchmark1 import config as b1cfg  # type: ignore
        return getattr(b1cfg, benchmark_attr, "")
    except ImportError:
        pass
    return ""
