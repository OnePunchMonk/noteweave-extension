"""
services/search/fusion/normalizer.py — Uniform paper dict shape.

Every provider returns `list[UniformPaper]`. Downstream code (dedupe,
rerank, exploration tool) consumes this shape exclusively.

Why a TypedDict instead of a dataclass: we pass these dicts into session
state, send them to the client webview, and JSON-serialize them. Keeping
them as plain dicts avoids constant `asdict()` calls.
"""
from __future__ import annotations

from typing import Any, Optional, TypedDict


class UniformPaper(TypedDict, total=False):
    title: str
    abstract: str
    authors: list[dict]              # [{"name": "..."}, ...]
    published: Optional[str]         # ISO date or year string
    publication_year: Optional[int]
    doi: Optional[str]
    source: str                      # "arxiv" | "openalex" | "biorxiv" | ...
    url: Optional[str]
    pdf_url: Optional[str]
    citation_count: int
    arxiv_id: Optional[str]
    tags: list[str]
    category: Optional[str]          # provider-specific category/subdomain
    venue: Optional[str]             # journal or conference name (S2, OpenAlex, PubMed)
    raw: dict[str, Any]              # opaque provider payload (debug)


def _authors_from_string(authors_str: Optional[str], sep: str = ";") -> list[dict]:
    if not authors_str:
        return []
    return [{"name": a.strip()} for a in authors_str.split(sep) if a.strip()]


def _authors_from_list(xs: Any) -> list[dict]:
    """Accept names as ["Alice", "Bob"] or [{"name": "Alice"}, ...] or OpenAlex authorships."""
    if not xs:
        return []
    out: list[dict] = []
    for x in xs:
        if isinstance(x, str):
            if x.strip():
                out.append({"name": x.strip()})
        elif isinstance(x, dict):
            # OpenAlex authorship: {"author": {"display_name": "..."}}
            if "author" in x and isinstance(x["author"], dict):
                n = x["author"].get("display_name") or x["author"].get("name")
                if n:
                    out.append({"name": str(n).strip()})
            elif "name" in x:
                out.append({"name": str(x["name"]).strip()})
            elif "display_name" in x:
                out.append({"name": str(x["display_name"]).strip()})
    return out


def empty_uniform(source: str) -> UniformPaper:
    return {
        "title": "",
        "abstract": "",
        "authors": [],
        "published": None,
        "publication_year": None,
        "doi": None,
        "source": source,
        "url": None,
        "pdf_url": None,
        "citation_count": 0,
        "arxiv_id": None,
        "tags": [],
        "category": None,
        "venue": None,
        "raw": {},
    }
