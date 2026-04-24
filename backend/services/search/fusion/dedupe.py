"""
services/search/fusion/dedupe.py — DOI / arXiv-id / title-author dedupe.

Papers surface across multiple providers (arXiv preprint → OpenAlex once
published, bioRxiv → PubMed, etc.). Dedupe keeps the richer copy.
"""
from __future__ import annotations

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
    # Use last-name-first-initial as a stable key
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
    return f"id:{id(paper)}"  # fallback — unique-per-object


def _score(paper: dict) -> int:
    """Higher score = more info; used to prefer the 'better' copy on collision."""
    s = 0
    if paper.get("abstract"):
        s += 5
    if paper.get("doi"):
        s += 3
    if paper.get("pdf_url"):
        s += 2
    if paper.get("citation_count"):
        s += 2
    if paper.get("authors"):
        s += 1
    if paper.get("published"):
        s += 1
    return s


def dedupe_papers(papers: list[dict]) -> list[dict]:
    """Return deduped list; on collision, keep the copy with the most fields.

    Preserves original order of the winner.
    """
    winners: dict[str, dict] = {}
    order: list[str] = []
    for p in papers:
        k = _dedup_key(p)
        if k not in winners:
            winners[k] = p
            order.append(k)
            continue
        if _score(p) > _score(winners[k]):
            # Preserve tags from the loser (provenance: "found in arxiv AND openalex")
            existing_tags = winners[k].get("tags") or []
            new_tags = p.get("tags") or []
            merged_tags = list(dict.fromkeys(existing_tags + new_tags))
            winners[k] = {**p, "tags": merged_tags}
    return [winners[k] for k in order]
