"""
services/search/fusion/pills.py — Load and resolve pill config.

A pill is a named bundle of provider hints for a research domain. The YAML
is copied verbatim from resxiv so the vocabulary stays interoperable.

Shape per pill:
    {
      "key": "artificial_intelligence",
      "label": "Artificial Intelligence & Machine Learning",
      "providers": {
        "_subdomains": ["..."],          # human-readable, not used for routing
        "openalex":  "*" | ["T10036",..],  # "*" = include with no topic filter
        "arxiv":     ["cs.AI", "cs.LG"],   # arXiv category codes
        "biorxiv":   ["bioinformatics"],   # bioRxiv category slugs
        "medrxiv":   ["Health Informatics"],
        "chemrxiv":  ["Theoretical and Computational Chemistry"],
        "pubmed":    [] | ["..."],         # list = run, absent = skip
        "pubchem":   [] | ["..."],
      }
    }
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import yaml


_PILLS_PATH = Path(__file__).parent / "pills.yaml"


@lru_cache(maxsize=1)
def _load_raw() -> list[dict[str, Any]]:
    with open(_PILLS_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    pills = raw.get("fusion_pills") or []
    if not isinstance(pills, list):
        return []
    return pills


def list_pills() -> list[dict[str, Any]]:
    """Return all pill definitions (list of dicts)."""
    return list(_load_raw())


def pill_keys() -> list[str]:
    return [p.get("key") for p in _load_raw() if p.get("key")]


def resolve_pill(key: str) -> Optional[dict[str, Any]]:
    """Return the pill dict for `key`, or None if unknown.

    Falls back to 'general' if key is empty / missing — so callers that
    pass a user-supplied key never blow up.
    """
    if not key:
        key = "general"
    for p in _load_raw():
        if p.get("key") == key:
            return p
    # Caller passed something unrecognised — fall back to general
    for p in _load_raw():
        if p.get("key") == "general":
            return p
    return None


def providers_for(key: str) -> dict[str, Any]:
    """Return the provider-hints dict of the given pill, sans `_subdomains`."""
    pill = resolve_pill(key) or {}
    provs = dict(pill.get("providers") or {})
    provs.pop("_subdomains", None)
    return provs
