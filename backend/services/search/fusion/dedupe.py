"""
services/search/fusion/dedupe.py — DOI / arXiv-id / title-author dedupe.

Papers surface across multiple providers (arXiv preprint → OpenAlex once
published, bioRxiv → PubMed, etc.). Dedupe keeps the richer copy AND
merges enriching fields across the duplicates so we never lose citation
counts or venue names just because the arXiv preprint got there first.
"""
from __future__ import annotations

import math
import re


_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]")


def _norm_title(title: str) -> str:
    if not title:
        return ""
    t = _PUNCT_RE.sub(" ", title.lower())
    return _WS_RE.sub(" ", t).strip()


def _first_author(authors: list[dict]) -> str:
    if not authors:
        return ""
    name = (authors[0] or {}).get("name") or ""
    parts = [p for p in name.split() if p]
    if not parts:
        return ""
    last = parts[-1].lower()
    initial = parts[0][:1].lower() if len(parts) > 1 else ""
    return f"{last}:{initial}"


def _dedup_key(paper: dict) -> str:
    """Return a stable dedup key, strongest identifier wins.

    Priority: DOI > arXiv id > (normalized-title + first-author).
    """
    doi = (paper.get("doi") or "").strip().lower()
    if doi:
        return f"doi:{doi}"
    aid = (paper.get("arxiv_id") or "").strip().lower()
    if aid:
        return f"arxiv:{aid}"
    t = _norm_title(paper.get("title", ""))
    fa = _first_author(paper.get("authors", []))
    if t:
        return f"t:{t}|a:{fa}"
    return f"id:{id(paper)}"


def _score(paper: dict) -> float:
    """Higher = more useful copy. Used to pick the canonical record on
    collision. Citations are log-weighted so a 30k-cite paper actually
    dominates a 0-cite preprint instead of tying it.
    """
    s = 0.0
    abstract = paper.get("abstract") or ""
    if abstract:
        # Long abstracts are slightly preferred over stub ones, but the
        # main signal is "do we have one at all".
        s += 4.0 + min(len(abstract) / 2000.0, 1.0)
    if paper.get("doi"):
        s += 3.0
    if paper.get("pdf_url"):
        s += 2.0
    cc = paper.get("citation_count") or 0
    if cc > 0:
        # log10(1) = 0, log10(10) = 1, log10(1000) = 3, log10(30000) ≈ 4.5.
        # Multiplied by 2 so a 100-cite paper gets +4 (matches abstract weight)
        # and a 30k-cite paper gets +9 (dominates anything else).
        s += 2.0 * math.log10(1 + cc)
    if paper.get("venue"):
        s += 1.0
    if paper.get("authors"):
        s += 1.0
    if paper.get("published") or paper.get("publication_year"):
        s += 1.0
    return s


# Fields that we accumulate from "loser" copies so enrichment isn't lost.
# For each: (field_name, merge_strategy)
#   "max"   — numeric, take the larger
#   "first" — take the first non-empty value seen
#   "longer"— take the longer string
_MERGEABLE_FIELDS: list[tuple[str, str]] = [
    ("citation_count", "max"),
    ("venue", "first"),
    ("doi", "first"),
    ("pdf_url", "first"),
    ("abstract", "longer"),
    ("published", "first"),
    ("publication_year", "first"),
    ("category", "first"),
]


def _merge_into(base: dict, other: dict) -> dict:
    """Return a copy of `base` enriched with non-empty fields from `other`."""
    merged = dict(base)
    for field, strategy in _MERGEABLE_FIELDS:
        b_val = merged.get(field)
        o_val = other.get(field)
        if not o_val:
            continue
        if strategy == "max":
            merged[field] = max(b_val or 0, o_val or 0)
        elif strategy == "first":
            if not b_val:
                merged[field] = o_val
        elif strategy == "longer":
            if not b_val or (isinstance(o_val, str) and len(o_val) > len(b_val or "")):
                merged[field] = o_val

    # authors: keep whichever list is longer
    a_b = merged.get("authors") or []
    a_o = other.get("authors") or []
    if len(a_o) > len(a_b):
        merged["authors"] = a_o

    # tags: union, preserves provenance ("found in arxiv AND openalex")
    tags_b = merged.get("tags") or []
    tags_o = other.get("tags") or []
    merged["tags"] = list(dict.fromkeys(tags_b + tags_o))

    # source: track the union so downstream knows where it came from
    src_b = merged.get("source") or ""
    src_o = other.get("source") or ""
    if src_b and src_o and src_b != src_o:
        # Stable order — sort so {"arxiv","openalex"} always reads "arxiv+openalex"
        merged["source"] = "+".join(sorted({s for s in (src_b, src_o) if s}))
    elif src_o and not src_b:
        merged["source"] = src_o

    return merged


def dedupe_papers(papers: list[dict]) -> list[dict]:
    """Return deduped list. On collision, MERGE fields rather than discard:
    the resulting record carries the best abstract, the highest citation
    count, the most informative venue, and a source string listing every
    provider that contributed.

    Output order: by best-record score descending, with the first-seen
    record winning on ties (so providers earlier in the schedule still
    get a slight tiebreak preference, but a high-cite OpenAlex result
    rises above a low-info arXiv preprint).
    """
    winners: dict[str, dict] = {}
    first_idx: dict[str, int] = {}
    for i, p in enumerate(papers):
        k = _dedup_key(p)
        if k not in winners:
            winners[k] = p
            first_idx[k] = i
            continue
        # Merge the new record into the existing one. The "primary" copy
        # is whichever scores higher; the other contributes its fields.
        existing = winners[k]
        if _score(p) > _score(existing):
            winners[k] = _merge_into(p, existing)
        else:
            winners[k] = _merge_into(existing, p)

    # Sort by final score desc, breaking ties by first-seen index.
    keys = list(winners.keys())
    keys.sort(key=lambda k: (-_score(winners[k]), first_idx[k]))
    return [winners[k] for k in keys]
