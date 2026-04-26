"""
services/search/fusion — Multi-provider paper search (pill-routed).

Public surface:
    from services.search.fusion import fusion_search, list_pills, resolve_pill

`fusion_search()` fans out across providers selected by the pill config,
normalizes, dedupes, and optionally reranks.

Pill routing maps a research domain (e.g. "artificial_intelligence",
"molecular_cellular_biology") to a set of providers + per-provider hints
(arXiv category codes, medRxiv category names, etc.). See pills.yaml.
"""
from services.search.fusion.fusion import fusion_search
from services.search.fusion.pills import list_pills, resolve_pill

__all__ = ["fusion_search", "list_pills", "resolve_pill"]
