"""ACL Anthology search client.

Wraps the `acl-anthology` PyPI package which loads the upstream XML data
dir (~50MB, refreshed on first call) into a queryable in-memory index.

Search strategy: scope by (venue, year) first using the collection ID
(e.g. `2024.acl-long`, `2023.emnlp-main`), then token-overlap rank the
titles within that volume. This is dramatically faster than scanning all
~100K papers per query.

PDFs are scriptable from `https://aclanthology.org/{paper_id}.pdf` —
plain nginx, no Cloudflare. Server-side fetch works fine.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 50

# Cached Anthology instance — first call clones/loads the data dir (~12s),
# subsequent calls are instant. We protect init with a lock so concurrent
# first-callers don't double-clone.
_anthology: Any = None
_init_lock = asyncio.Lock()


# Map venue token + track to the anthology collection id.
# ACL/EMNLP/NAACL etc. have multiple tracks (long, short, demo, findings,
# student-research-workshop, etc.). We probe a fixed priority list and
# return the union of papers found.
_TRACK_PRIORITY = ("long", "short", "main", "findings", "demo", "srw", "tutorial")


def _normalize_venue(token: str) -> str:
    """`token` like 'acl', 'emnlp', 'naacl' → anthology collection prefix."""
    t = token.strip().lower()
    # Normalize common aliases
    if t in ("aacl-ijcnlp", "aacl"):
        return "aacl-ijcnlp"
    if t == "lrec-coling":
        return "lrec-coling"
    return t


def _candidate_collection_ids(venue: str, year: int) -> list[str]:
    """Build candidate collection IDs to probe, in priority order.

    For ACL 2024 we try: 2024.acl, 2024.acl-long, 2024.acl-short, etc.
    The Anthology stores each track as a separate volume under the same
    parent collection — get_collection returns the parent if it exists.
    """
    v = _normalize_venue(venue)
    return [f"{year}.{v}"]


async def _get_anthology() -> Any:
    """Lazy-load the Anthology singleton. First call: ~12s clone+parse.
    Subsequent calls: instant."""
    global _anthology
    if _anthology is not None:
        return _anthology
    async with _init_lock:
        if _anthology is not None:
            return _anthology
        loop = asyncio.get_event_loop()

        def _init() -> Any:
            from acl_anthology import Anthology
            return Anthology.from_repo()

        _anthology = await loop.run_in_executor(None, _init)
        log.info("ACL Anthology loaded (%d collections)", len(_anthology.collections))
    return _anthology


def _paper_to_dict(paper: Any, venue_token: str | None = None) -> dict:
    """Convert an acl_anthology Paper to the shared Paper dict shape."""
    title = ""
    abstract = ""
    try:
        title = paper.title.as_text() or ""
    except Exception:
        pass
    try:
        if paper.abstract:
            abstract = paper.abstract.as_text() or ""
    except Exception:
        pass

    authors: list[str] = []
    try:
        for a in paper.authors:
            name = getattr(a, "name", None) or str(a)
            if name:
                authors.append(str(name))
    except Exception:
        pass

    pdf_url = None
    try:
        if paper.pdf:
            pdf_url = paper.pdf.url
    except Exception:
        pass

    full_id = str(getattr(paper, "full_id", "") or "")
    venue_label = (venue_token or "").upper() if venue_token else "ACL Anthology"

    return {
        "title": title.strip(),
        "authors": authors,
        "year": paper.year if hasattr(paper, "year") else None,
        "abstract": abstract.strip(),
        "doi": None,
        "arxiv_id": None,
        "venue": venue_label,
        "source": "anthology",
        "paperclip_source": "anthology",
        "document_id": f"anthology:{full_id}",
        "url": f"https://aclanthology.org/{full_id}" if full_id else None,
        "pdf_url": pdf_url,
        "citation_count": 0,
        "score": None,
    }


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 2}


def _rank_papers(papers: list[Any], query: str, limit: int) -> list[Any]:
    """Token-overlap ranking — picks papers whose title shares the most
    significant tokens with the query. Cheap, no LLM."""
    q_tokens = _tokenize(query)
    if not q_tokens:
        return papers[:limit]
    scored: list[tuple[int, Any]] = []
    for p in papers:
        try:
            t = p.title.as_text() or ""
        except Exception:
            continue
        overlap = len(_tokenize(t) & q_tokens)
        if overlap == 0:
            continue
        scored.append((overlap, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:limit]]


async def search_anthology(
    query: str,
    *,
    venue: str | None = None,
    year: int | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict]:
    """Search ACL Anthology for papers matching `query`, scoped by venue+year
    when provided. Returns Paper-shape dicts. Errors return [] — never raises.

    `venue` is a token like 'acl', 'emnlp', 'naacl', 'coling', 'eacl'.
    """
    if not query or not query.strip():
        return []
    limit = max(1, min(_MAX_LIMIT, int(limit) or _DEFAULT_LIMIT))

    try:
        a = await _get_anthology()
    except Exception as e:
        log.warning("anthology init failed: %s: %s", type(e).__name__, e)
        return []

    loop = asyncio.get_event_loop()

    def _do_search() -> list[dict]:
        candidates: list[Any] = []
        venue_token = _normalize_venue(venue) if venue else None

        if venue and year:
            # Scoped: collect papers from the parent collection (matches all
            # tracks like -long, -short, -main, -findings, -demo).
            coll_id = f"{year}.{venue_token}"
            coll = a.get_collection(coll_id)
            if coll is not None:
                for vol in coll.volumes():
                    candidates.extend(vol.papers())
        else:
            # Unscoped: fall back to a broad title scan. Scope by year if
            # given. This is slower (~4s for 100K papers) but useful when
            # the user says "ACL transformer paper" without a year.
            for paper in a.papers():
                if year and getattr(paper, "year", None) != year:
                    continue
                if venue_token:
                    pid = str(getattr(paper, "full_id", "") or "")
                    if f".{venue_token}-" not in pid and f".{venue_token}." not in pid:
                        continue
                candidates.append(paper)

        if not candidates:
            return []
        ranked = _rank_papers(candidates, query, limit)
        return [_paper_to_dict(p, venue_token) for p in ranked]

    import time as _t
    t0 = _t.monotonic()
    try:
        papers = await loop.run_in_executor(None, _do_search)
    except Exception as e:
        log.warning(
            "anthology.search venue=%s year=%s q=%r failed: %s: %s",
            venue, year, query[:80], type(e).__name__, e,
        )
        return []
    elapsed_ms = int((_t.monotonic() - t0) * 1000)
    log.info(
        "anthology.search venue=%s year=%s q=%r → %d papers in %dms",
        venue, year, query[:80], len(papers), elapsed_ms,
    )
    return papers


async def fanout_anthology(plans: list[dict]) -> list[dict]:
    """Run multiple anthology plans in parallel and concat results."""
    if not plans:
        return []
    coros = [
        search_anthology(
            (p.get("query") or "").strip(),
            venue=p.get("venue"),
            year=p.get("year"),
            limit=int(p.get("limit", _DEFAULT_LIMIT)),
        )
        for p in plans
    ]
    results = await asyncio.gather(*coros, return_exceptions=True)
    out: list[dict] = []
    seen: set[str] = set()
    raw_total = 0
    for sub in results:
        if isinstance(sub, Exception):
            log.warning("anthology plan failed: %s", sub)
            continue
        raw_total += len(sub)
        for p in sub:
            doc_id = p.get("document_id") or ""
            if doc_id in seen:
                continue
            seen.add(doc_id)
            out.append(p)
    log.info(
        "anthology.fanout plans=%d raw_total=%d merged=%d",
        len(plans), raw_total, len(out),
    )
    return out
