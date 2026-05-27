"""
services/search/paperclip_client.py — Async client over the gxl-paperclip SDK.

Paperclip (paperclip.gxl.ai) indexes ~11M full-text papers (bioRxiv +
medRxiv + PMC + arXiv) plus ~150M OpenAlex abstracts. The official SDK is
synchronous, so this module wraps every call in `asyncio.to_thread` and
adds higher-level helpers for the patterns we hit in practice: native
multi-query search, server-side relevance filter, and full-text fetch.

Auth: SDK reads either $PAPERCLIP_API_KEY or ~/.paperclip/credentials.json
(from `paperclip login`). Both work; no extra wiring needed.

Top-level entry points:
    await search(query, limit=15, **filters)        → list[Paper]
    await lookup(field, value, limit=25)            → list[Paper]
    await sql(query)                                → list[dict]   (raw rows)
    await searches(queries, limit=15, **filters)    → SearchHandle  (native parallel + merge)
    await filter_results(handle, query)             → list[Paper]   (LLM relevance filter)
    await recall_results(result_id)                 → list[Paper]   (refetch by id)
    await fetch_paper(document_id, lines=100)       → str           (full-text excerpt)
    await fanout(plans)                             → list[Paper]   (mixed search/lookup, RRF-merged)

`Paper` is a plain dict with the canonical fields used across the backend:
    title, authors, year, doi, arxiv_id, abstract, venue, source,
    paperclip_source, document_id, url, pdf_url, citation_count, score.

Errors: callers see empty lists / None on failure. Internally we map the
SDK's typed exceptions (`AuthError`, `RateLimitError`, `RequestTimeoutError`,
`ServerError`, `NetworkError`, `NotFoundError`) through `_safe_call` so we
log at the right severity and propagate `RateLimitError.retry_after` upward
when present (see `LastError` for the surfaced detail).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
# `search()` below takes a kwarg literally named `type=` (maps to paperclip's
# --article-type filter). Inside that function the builtin `type` is shadowed,
# so any `type(e).__name__` call in its exception handlers raises
# "NoneType not callable" and masks the real underlying error (e.g. RateLimitError).
# We bind the builtin under a non-shadowed alias for use in all handlers.
from builtins import type as _builtin_type
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable, Literal, Sequence

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Supported sources on paperclip. arXiv covers CS/ML/physics/math preprints;
# the rest are biomedical. abstracts_only is OpenAlex (title + abstract).
# Pinned from the installed SDK's source catalog so additions on the
# paperclip side (e.g. when ctg/registries actually land) propagate without
# editing this file. Falls back to a known-good set if the SDK constant is
# renamed in a future release. We omit the FDA keys — paperclip's FDA rows
# are nearly bare (opaque `fda_*` document_id, no DOI/URL/accession), so
# we discover FDA docs via openFDA directly (services/search/fda_client.py)
# rather than through paperclip.
try:
    from gxl_paperclip.sources import _VALID_KEYS as _SDK_SOURCES
    SOURCES = tuple(sorted(k for k in _SDK_SOURCES if not k.startswith("fda")))
except Exception:
    SOURCES = ("biorxiv", "medrxiv", "pmc", "arxiv", "abstracts")
SORT_MODES = ("relevance", "date")
RANKING_MODES = ("hybrid", "bm25", "vector")
MATCH_MODES = ("any", "all", "50%", "75%", "phrase")

# Fields the `lookup` command accepts. PMC-only fields silently produce
# zero matches outside PMC; we don't try to "fix" that — caller's choice.
LOOKUP_FIELDS = (
    "doi", "title", "author", "abstract", "source", "month_year", "date",
    "pmc", "pmid", "journal", "publisher", "type", "keywords",
    "category", "license", "year", "volume", "issue", "issn", "arxiv",
)

# Re-export the SDK's typed errors. Importing lazily inside _client() avoids
# blowing up at module import time when the SDK isn't installed (CI, tests).
_SDK_ERRORS: tuple[type[Exception], ...] = (Exception,)


# ---------------------------------------------------------------------------
# SDK client (lazy, process-cached)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _client():
    """Return a process-wide PaperclipClient. Lazy — module import never
    triggers an HTTP probe or credentials check."""
    global _SDK_ERRORS
    from gxl_paperclip import (
        PaperclipClient,
        AuthError, RateLimitError, NotFoundError,
        ServerError, RequestTimeoutError, NetworkError,
        PaperclipError,
    )
    _SDK_ERRORS = (
        AuthError, RateLimitError, NotFoundError,
        ServerError, RequestTimeoutError, NetworkError, PaperclipError,
    )
    return PaperclipClient.from_env()


def paperclip_available() -> bool:
    """Cheap probe — true iff SDK imports and credentials resolve. Does not
    make a network call."""
    try:
        _client()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Typed result envelope for surfacing errors to callers that want them
# ---------------------------------------------------------------------------

@dataclass
class LastError:
    """Surfaced when a call returns empty AND the caller wants to know why.
    Most call sites are OK with empty lists; this is a side-channel for
    tools that need to flag rate-limit vs. real "no results"."""
    kind: str          # "auth" | "rate_limit" | "timeout" | "server" | "network" | "other"
    message: str
    retry_after: float | None = None


_thread_last_error: dict[int, LastError] = {}


def _record_error(exc: BaseException) -> LastError:
    """Map an SDK exception to a LastError envelope and stash it on the
    calling task. Use `last_error()` to read it after a call returned []."""
    name = type(exc).__name__
    msg = str(exc) or name
    if name == "AuthError":
        kind = "auth"
        log.error("paperclip auth failure: %s", msg)
    elif name == "RateLimitError":
        kind = "rate_limit"
        log.warning("paperclip rate-limited: %s", msg)
    elif name == "RequestTimeoutError":
        kind = "timeout"
        log.warning("paperclip timeout: %s", msg)
    elif name == "NotFoundError":
        kind = "not_found"
        log.info("paperclip not_found: %s", msg)
    elif name == "ServerError":
        kind = "server"
        log.warning("paperclip server error: %s", msg)
    elif name == "NetworkError":
        kind = "network"
        log.warning("paperclip network error: %s", msg)
    else:
        kind = "other"
        log.warning("paperclip error (%s): %s", name, msg)
    retry_after = getattr(exc, "retry_after", None)
    err = LastError(kind=kind, message=msg, retry_after=retry_after)
    try:
        task = asyncio.current_task()
        if task is not None:
            _thread_last_error[id(task)] = err
    except RuntimeError:
        pass
    return err


def last_error() -> LastError | None:
    """Return the most recent paperclip error on the current task (if any)."""
    try:
        task = asyncio.current_task()
        if task is not None:
            return _thread_last_error.get(id(task))
    except RuntimeError:
        return None
    return None


# ---------------------------------------------------------------------------
# Paper normalization
# ---------------------------------------------------------------------------

_DOC_PREFIX_TO_VENUE = {
    "arx_": "arXiv preprint",
    "bio_": "bioRxiv preprint",
    "med_": "medRxiv preprint",
    "PMC":  "PMC",
    "NCT":  "ClinicalTrials.gov",
    "nct_": "ClinicalTrials.gov",
    "fda_": "FDA",
}


def _arxiv_id_from(document_id: str | None) -> str | None:
    """Extract the arXiv ID from a paperclip document_id like 'arx_2401.12345'."""
    if isinstance(document_id, str) and document_id.startswith("arx_"):
        return document_id[4:]
    return None


def _paper_from_search_row(row: dict) -> dict:
    """Normalize a paperclip result row (from search/lookup/searches) to the
    shared Paper dict shape used across the backend. Title / authors / year /
    venue are *always* populated when paperclip returned the row at all —
    those four fields are the contract the exploration agent relies on.

    OpenAlex (`abstracts_only`) rows return {} — abstract-only papers can't
    be downloaded for full-text analysis, so surfacing them is misleading.
    arXiv / bioRxiv / medRxiv / PMC all flow through: arXiv downloads from
    the server, the rest go through the client-side fetch_pdf action which
    uses the user's IP to bypass Cloudflare's bot challenges."""
    if not isinstance(row, dict):
        return {}

    doi = (row.get("doi") or "").strip() or None
    document_id = row.get("document_id") or None
    arxiv_id = _arxiv_id_from(document_id)

    raw_source = (row.get("source") or "").strip().lower() or None
    # paperclip occasionally tags PMC-mirror'd bioRxiv papers as "biomedrxiv";
    # normalize to "biorxiv" so the rest of the pipeline has one label.
    if raw_source == "biomedrxiv":
        raw_source = "biorxiv"
    # Infer source from document_id prefix when paperclip didn't tag it.
    if not raw_source and isinstance(document_id, str):
        if document_id.startswith("arx_"):
            raw_source = "arxiv"
        elif document_id.startswith("bio_"):
            raw_source = "biorxiv"
        elif document_id.startswith("med_"):
            raw_source = "medrxiv"
        elif document_id.startswith("pmc_") or document_id.startswith("PMC"):
            raw_source = "pmc"
        elif document_id.startswith("NCT") or document_id.startswith("nct_"):
            raw_source = "ctg"
        elif document_id.startswith("fda_"):
            raw_source = "fda"

    # OpenAlex is abstract-only — no PDF anywhere to fetch. Drop it so the
    # agent never picks a paper it can't actually read. paperclip uses
    # `abstracts` in the new SDK and `abstracts_only` in older builds.
    if raw_source in ("openalex", "abstracts_only", "abstracts"):
        return {}
    # paperclip's FDA rows are opaque (only document_id + title, no accession
    # number) — we can't build a PDF URL from them. Drop here; the dedicated
    # FDA discovery path (services/search/fda_client.py) supplies real rows.
    if raw_source in ("fda", "fda_docs", "fda_openfda"):
        return {}
    # Unknown source with no inferable provenance: drop, can't build a fetch URL.
    if raw_source is None:
        return {}

    # Authors come as a comma-joined string from paperclip; split + trim.
    authors_raw = row.get("authors") or ""
    if isinstance(authors_raw, str):
        authors = [a.strip().rstrip("*").strip() for a in authors_raw.split(",") if a.strip()]
    elif isinstance(authors_raw, list):
        authors = [a for a in authors_raw if isinstance(a, str) and a.strip()]
    else:
        authors = []

    # Venue resolution. PMC's journal_title is a real venue (e.g. "Nature
    # Medicine"). Everything else gets a friendlier source label so the
    # downstream UI never shows raw "arxiv" / "biorxiv".
    journal = (row.get("journal") or "").strip()
    source = raw_source
    if journal:
        venue = journal
    elif source == "arxiv":
        venue = "arXiv preprint"
    elif source in ("biorxiv", "biomedrxiv"):
        # paperclip occasionally tags PMC-mirror'd bioRxiv papers as
        # "biomedrxiv"; normalize so the user sees one label.
        venue = "bioRxiv preprint"
    elif source == "medrxiv":
        venue = "medRxiv preprint"
    elif source == "pmc":
        venue = "PMC"
    elif source == "ctg":
        venue = "ClinicalTrials.gov"
    elif source == "fda":
        venue = "FDA"
    elif source == "openalex":
        venue = "OpenAlex"
    elif source:
        # Capitalize unknown source labels so they don't look like raw enums.
        venue = source.title() if source.islower() else source
    else:
        # Fall back to document_id prefix when source is missing.
        venue = "unknown"
        for prefix, label in _DOC_PREFIX_TO_VENUE.items():
            if isinstance(document_id, str) and document_id.startswith(prefix):
                venue = label
                break

    abstract = (row.get("abstract_snippet") or row.get("tldr") or "").strip()

    # Best-effort landing page + PDF URL. Different sources have different
    # PDF endpoints; we encode the canonical ones here so the download
    # pipeline can fetch the paper without needing the paperclip server.
    url = None
    pdf_url = None
    if doi:
        url = f"https://doi.org/{doi}"
    elif arxiv_id:
        url = f"https://arxiv.org/abs/{arxiv_id}"

    # Best-effort canonical PDF URL per source. arXiv is fetched server-side
    # by DownloadManager; bio/med/PMC URLs are passed to the client-side
    # fetch_pdf action which retries with a browser UA from the user's IP.
    # The exploration tool also builds source-specific candidate URLs at
    # fetch time, so this is just the primary hint.
    if arxiv_id:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    elif source == "biorxiv" and doi:
        pdf_url = f"https://www.biorxiv.org/content/{doi}.full.pdf"
    elif source == "medrxiv" and doi:
        pdf_url = f"https://www.medrxiv.org/content/{doi}.full.pdf"
    elif source == "pmc":
        pmcid = None
        if isinstance(document_id, str):
            if document_id.upper().startswith("PMC"):
                pmcid = document_id.upper()
            elif document_id.startswith("pmc_"):
                pmcid = "PMC" + document_id[len("pmc_"):].lstrip("PMCpmc")
        if pmcid:
            pdf_url = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/"
    elif source == "ctg":
        # ClinicalTrials.gov PDF requires a filename lookup against the v2
        # API — we don't know it server-side, so leave pdf_url=None. The
        # client-side PdfFetcher resolves the filename + builds the canonical
        # CDN URL when it sees a ctg paper. We pass the NCT id via the `url`
        # field so PdfFetcher can extract it.
        nct_id = None
        if isinstance(document_id, str):
            if document_id.startswith("NCT"):
                nct_id = document_id
            elif document_id.startswith("nct_"):
                nct_id = "NCT" + document_id[len("nct_"):]
        if nct_id:
            url = f"https://clinicaltrials.gov/study/{nct_id}"

    # `source` is the user-visible label; we deliberately do NOT mention
    # paperclip here so client filenames / UI surfaces stay clean. The
    # `paperclip_source` field (internal) keeps the routing info we may
    # need for debugging / per-source retry logic.
    if source == "arxiv":
        public_source = "arxiv"
    elif source in ("biorxiv", "biomedrxiv"):
        public_source = "biorxiv"
    elif source == "medrxiv":
        public_source = "medrxiv"
    elif source == "pmc":
        public_source = "pmc"
    elif source == "ctg":
        public_source = "ctg"
    elif source == "fda":
        public_source = "fda"
    elif source == "openalex":
        public_source = "openalex"
    else:
        public_source = source or "preprint"

    return {
        "title": (row.get("title") or "").strip(),
        "authors": authors,
        "year": row.get("pub_year"),
        "abstract": abstract,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "venue": venue,
        "source": public_source,
        "paperclip_source": source,        # kept for diagnostics, not user-visible
        "document_id": document_id,
        "url": url,
        "pdf_url": pdf_url,
        "citation_count": 0,
        "score": row.get("score"),
    }


def _papers_from_result_id(result_id: str | None) -> list[dict]:
    """Pull the structured `papers` list from a paperclip result_id."""
    if not result_id:
        return []
    try:
        data = _client().results.get(result_id)
    except _SDK_ERRORS as e:
        _record_error(e)
        return []
    return ((data.raw or {}).get("result_data") or {}).get("papers") or []


# ---------------------------------------------------------------------------
# Sync workers (run on a thread to keep the event loop free)
# ---------------------------------------------------------------------------

def _do_search_sync(query: str, kwargs: dict, extra_argv: list[str]) -> tuple[str | None, list[dict]]:
    """Run search and return (result_id, papers).

    The SDK's typed `search()` method covers most flags. Anything not in the
    signature (`ranking`, `metadata`, `regex`, `count`, `tag`, `recent`) goes
    through `execute("search", argv)` which the SDK shell-quotes for us.
    """
    c = _client()
    if extra_argv:
        # Fall back to the escape hatch so we can pass --ranking / --tag / etc.
        argv: list[str] = []
        if isinstance(kwargs.get("limit"), int):
            argv += ["-n", str(kwargs["limit"])]
        if kwargs.get("source"):
            argv += ["--source", str(kwargs["source"])]
        if kwargs.get("author"):
            argv += ["-a", str(kwargs["author"])]
        if kwargs.get("journal"):
            argv += ["--journal", str(kwargs["journal"])]
        if kwargs.get("year") is not None:
            argv += ["--year", str(kwargs["year"])]
        if kwargs.get("type"):
            argv += ["--article-type", str(kwargs["type"])]
        if kwargs.get("category"):
            argv += ["--category", str(kwargs["category"])]
        if kwargs.get("since"):
            argv += ["--since", str(kwargs["since"])]
        if kwargs.get("sort"):
            argv += ["--sort", str(kwargs["sort"])]
        if kwargs.get("mode"):
            argv += ["-m", str(kwargs["mode"])]
        if kwargs.get("exact"):
            argv += ["--exact"]
        if kwargs.get("all"):
            argv += ["--all"]
        argv += extra_argv
        argv.append(query)
        exec_res = c.execute("search", argv)
    else:
        exec_res = c.search(query, **kwargs)
    rid = exec_res.result_id
    return rid, _papers_from_result_id(rid)


def _do_lookup_sync(field: str, value: str, limit: int) -> tuple[str | None, list[dict]]:
    c = _client()
    exec_res = c.lookup(field, value, limit=limit)
    rid = exec_res.result_id
    return rid, _papers_from_result_id(rid)


def _do_sql_sync(query: str, source: str | None) -> list[dict]:
    c = _client()
    kwargs: dict[str, Any] = {}
    if source:
        kwargs["source"] = source
    exec_res = c.sql(query, **kwargs)
    if not exec_res.result_id:
        return []
    data = c.results.get(exec_res.result_id)
    rd = (data.raw or {}).get("result_data") or {}
    return rd.get("rows") or rd.get("papers") or []


_ACCUMULATED_RE = re.compile(r"accumulated into:\s*(s_[a-f0-9]+)", re.IGNORECASE)


def _do_searches_sync(queries: list[str], argv_extra: list[str]) -> tuple[str | None, list[dict]]:
    """Run native `paperclip searches Q1 Q2 ...` for parallel server-side
    multi-query. Returns the merged result_id (parsed from output) and its
    papers list."""
    c = _client()
    argv = list(argv_extra) + ["--quiet"] + queries
    exec_res = c.execute("searches", argv)
    # `searches` emits "All results accumulated into: s_xxx" — that's the
    # merged ID, not the manifest ID exposed via exec_res.result_id.
    out = exec_res.output or ""
    m = _ACCUMULATED_RE.search(out)
    merged = m.group(1) if m else exec_res.result_id
    return merged, _papers_from_result_id(merged)


def _do_filter_sync(result_id: str, query: str, require: int | None = None) -> tuple[str | None, list[dict]]:
    """Server-side LLM relevance filter against an existing result set.
    `filter` updates the result in place — same result_id, narrower papers."""
    c = _client()
    argv: list[str] = ["--from", result_id]
    if require is not None:
        argv += ["--require", str(int(require))]
    argv.append(query)
    exec_res = c.execute("filter", argv)
    rid = exec_res.result_id or result_id
    return rid, _papers_from_result_id(rid)


def _do_fetch_paper_sync(document_id: str, lines: int) -> str:
    """Read a paper's full-text via `papers.head /papers/<id>/content.lines`.
    Returns the raw text (empty on failure)."""
    c = _client()
    path = f"/papers/{document_id}/content.lines"
    res = c.papers.head(path, lines=lines)
    return res.output or ""


# ---------------------------------------------------------------------------
# Public async API
# ---------------------------------------------------------------------------

async def search(
    query: str,
    *,
    limit: int = 15,
    source: str | Sequence[str] | None = None,
    exact: bool = False,
    since: str | None = None,
    sort: Literal["relevance", "date"] | None = None,
    author: str | None = None,
    journal: str | None = None,
    year: int | str | None = None,
    type: str | None = None,
    category: str | None = None,
    mode: Literal["any", "all", "50%", "75%", "phrase"] | None = None,
    ranking: Literal["hybrid", "bm25", "vector"] | None = None,
    metadata: bool = False,
    regex: bool = False,
    recent: bool = False,
    tag: str | None = None,
    all: bool = False,
    timeout: float | None = None,
    return_result_id: bool = False,
) -> list[dict] | tuple[str | None, list[dict]]:
    """Hybrid BM25+vector search over the paperclip corpus.

    All flags map 1:1 to the CLI / SDK. Flags not exposed on the SDK's typed
    `search()` (`ranking`, `metadata`, `regex`, `recent`, `tag`) are routed
    through `execute("search", argv)`.

    Args:
        ranking: hybrid (default) | bm25 | vector. Override the retrieval
            backend. Use bm25 for exact-phrase / identifier-like queries and
            vector for conceptual ones; hybrid is the right default.
        metadata: if True, search title+authors+journal only (no full text).
            Cheaper and more precise when the user named a paper by title.
        regex: treat query as a regex pattern (trigram-indexed). Use for
            "anything mentioning kinase|enzyme".
        recent: shorthand for `since="1y"` from the CLI; honored when set.
        tag: name a result bucket so future `searches --tag=NAME` calls
            accumulate into the same bucket. Rarely useful from Python; we
            handle merging in-process for the agent.
        return_result_id: when True, returns (result_id, papers) so callers
            can chain `filter_results()` / `map_` against the same set.

    Returns:
        list[Paper], or (result_id, list[Paper]) when return_result_id=True.
    """
    if not query or not query.strip():
        return ((None, []) if return_result_id else [])

    kwargs: dict[str, Any] = {"limit": int(limit)}
    if source:
        kwargs["source"] = source if isinstance(source, str) else ",".join(source)
    if exact: kwargs["exact"] = True
    if since: kwargs["since"] = since
    if sort: kwargs["sort"] = sort
    if author: kwargs["author"] = author
    if journal: kwargs["journal"] = journal
    if year is not None: kwargs["year"] = year
    if type: kwargs["type"] = type
    if category: kwargs["category"] = category
    if mode: kwargs["mode"] = mode
    if all: kwargs["all"] = True
    if timeout: kwargs["timeout"] = timeout

    # Flags not on the SDK signature — go through execute().
    extra_argv: list[str] = []
    if ranking: extra_argv += ["--ranking", ranking]
    if metadata: extra_argv += ["-M"]
    if regex: extra_argv += ["-r"]
    if recent: extra_argv += ["--recent"]
    if tag: extra_argv += ["--tag", tag]

    _t0 = time.monotonic()
    try:
        rid, rows = await asyncio.to_thread(_do_search_sync, query, kwargs, extra_argv)
    except _SDK_ERRORS as e:
        _record_error(e)
        log.info(
            "paperclip.search FAILED query=%r kwargs=%s extra=%s err=%s:%s",
            query[:120], kwargs, extra_argv, _builtin_type(e).__name__, e,
        )
        return ((None, []) if return_result_id else [])
    except Exception as e:
        log.warning("paperclip.search unexpected error: %s: %s", _builtin_type(e).__name__, e)
        return ((None, []) if return_result_id else [])

    papers = [p for p in (_paper_from_search_row(r) for r in rows) if p.get("title")]
    elapsed_ms = int((time.monotonic() - _t0) * 1000)
    # Log what came back so it's diff-able against agent inputs — paperclip
    # is regular HTTP (not an LLM), so it never appears in Portkey traces.
    # This is the only place to see "what did paperclip actually return".
    sample_titles = [
        (p.get("title") or "")[:80] for p in papers[:3]
    ]
    log.info(
        "paperclip.search query=%r limit=%d -> %d results in %dms; sample=%s",
        query[:120], kwargs.get("limit", limit), len(papers), elapsed_ms, sample_titles,
    )
    return ((rid, papers) if return_result_id else papers)


async def lookup(
    field: str,
    value: str,
    *,
    limit: int = 25,
    return_result_id: bool = False,
) -> list[dict] | tuple[str | None, list[dict]]:
    """Metadata field lookup — DOI / PMC / PMID / author / title / journal /
    year / arxiv / keywords. Match is substring + case-insensitive."""
    if not field or not value:
        return ((None, []) if return_result_id else [])
    if field not in LOOKUP_FIELDS:
        log.warning("paperclip.lookup: unknown field %r — passing through", field)
    try:
        rid, rows = await asyncio.to_thread(_do_lookup_sync, field, value, int(limit))
    except _SDK_ERRORS as e:
        _record_error(e)
        return ((None, []) if return_result_id else [])
    except Exception as e:
        log.warning("paperclip.lookup unexpected error: %s: %s", type(e).__name__, e)
        return ((None, []) if return_result_id else [])
    papers = [p for p in (_paper_from_search_row(r) for r in rows) if p.get("title")]
    return ((rid, papers) if return_result_id else papers)


async def sql(query: str, *, source: str | None = None) -> list[dict]:
    """Read-only SQL against the `documents` table. SELECT only, 200-row
    cap, 15s server timeout.

    Schema (PMC-only columns are NULL for other sources):
        id, title, doi, authors, source, abstract_text, pub_date,
        journal_title, article_type, pmid, keywords (jsonb),
        categories (jsonb), pub_year (int), created_at.
    """
    try:
        return await asyncio.to_thread(_do_sql_sync, query, source)
    except _SDK_ERRORS as e:
        _record_error(e)
        return []
    except Exception as e:
        log.warning("paperclip.sql unexpected error: %s: %s", type(e).__name__, e)
        return []


# ---------------------------------------------------------------------------
# Native multi-query search (single round-trip, server-side merged)
# ---------------------------------------------------------------------------

@dataclass
class SearchHandle:
    """Cheap, chainable reference to a server-side result set.

    Returned by `searches()`. Pass it to `filter_results()` or `recall_results()`
    to operate on the same set without retransmitting papers.
    """
    result_id: str | None
    papers: list[dict] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.result_id)


async def searches(
    queries: Sequence[str],
    *,
    limit: int = 15,
    source: str | Sequence[str] | None = None,
    exact: bool = False,
    recent: bool = False,
    tag: str | None = None,
    mode: Literal["any", "all", "50%", "75%", "phrase"] | None = None,
) -> SearchHandle:
    """Run multiple search queries in parallel on paperclip's side and merge
    server-side. One HTTP round-trip instead of N. Use this whenever you have
    2+ query variants for the same intent.

    The merged result_id can be passed to `filter_results()` (LLM relevance
    filter) or `recall_results()` (refetch) without resending papers.
    """
    qs = [q.strip() for q in queries if q and q.strip()]
    if not qs:
        return SearchHandle(result_id=None, papers=[])

    argv: list[str] = ["-n", str(int(limit))]
    if source:
        s = source if isinstance(source, str) else ",".join(source)
        argv += ["--source", s]
    if exact: argv += ["--exact"]
    if recent: argv += ["--recent"]
    if tag: argv += ["--tag", tag]
    if mode: argv += ["-m", mode]

    try:
        merged_id, rows = await asyncio.to_thread(_do_searches_sync, qs, argv)
    except _SDK_ERRORS as e:
        _record_error(e)
        return SearchHandle(result_id=None, papers=[])
    except Exception as e:
        log.warning("paperclip.searches unexpected error: %s: %s", type(e).__name__, e)
        return SearchHandle(result_id=None, papers=[])

    papers = [p for p in (_paper_from_search_row(r) for r in rows) if p.get("title")]
    return SearchHandle(result_id=merged_id, papers=papers)


async def filter_results(
    handle_or_id: SearchHandle | str,
    query: str,
    *,
    require: int | None = None,
) -> list[dict]:
    """LLM relevance filter — narrow an existing result set down to papers
    matching `query`. Server-side, ~2-3s typical. Replaces our local rerank
    for paperclip-sourced results."""
    rid = handle_or_id.result_id if isinstance(handle_or_id, SearchHandle) else handle_or_id
    if not rid or not query.strip():
        return []
    try:
        _, rows = await asyncio.to_thread(_do_filter_sync, rid, query, require)
    except _SDK_ERRORS as e:
        _record_error(e)
        return []
    except Exception as e:
        log.warning("paperclip.filter unexpected error: %s: %s", type(e).__name__, e)
        return []
    return [p for p in (_paper_from_search_row(r) for r in rows) if p.get("title")]


async def recall_results(result_id: str) -> list[dict]:
    """Refetch a previously-saved result set by ID. Use for cross-call
    continuity within a session."""
    if not result_id:
        return []
    try:
        rows = await asyncio.to_thread(_papers_from_result_id, result_id)
    except _SDK_ERRORS as e:
        _record_error(e)
        return []
    except Exception as e:
        log.warning("paperclip.recall unexpected error: %s: %s", type(e).__name__, e)
        return []
    return [p for p in (_paper_from_search_row(r) for r in rows) if p.get("title")]


# ---------------------------------------------------------------------------
# Full-text fetch (for paperclip-sourced papers only — saves a PDF download)
# ---------------------------------------------------------------------------

async def fetch_paper(document_id: str, *, lines: int = 100) -> str:
    """Return the first `lines` lines of a paperclip paper's full text.
    document_id is the paperclip ID (e.g. 'bio_4f78753a6feb', 'PMC7194329',
    'arx_2401.12345'). Returns empty string on failure.

    For paperclip-sourced papers this is faster + free vs. our PDF pipeline."""
    if not document_id:
        return ""
    try:
        return await asyncio.to_thread(_do_fetch_paper_sync, document_id, int(lines))
    except _SDK_ERRORS as e:
        _record_error(e)
        return ""
    except Exception as e:
        log.warning("paperclip.fetch_paper unexpected error: %s: %s", type(e).__name__, e)
        return ""


# ---------------------------------------------------------------------------
# Fan-out: mixed search/lookup with RRF merge (kept for the LLM router)
# ---------------------------------------------------------------------------

def _dedup_key(p: dict) -> str:
    """Stable identifier for cross-call deduplication."""
    if p.get("doi"):
        return f"doi:{p['doi'].lower()}"
    if p.get("arxiv_id"):
        return f"arx:{p['arxiv_id'].lower()}"
    if p.get("document_id"):
        return f"id:{p['document_id'].lower()}"
    return f"t:{(p.get('title') or '').lower()[:80]}"


async def fanout(plans: Iterable[dict]) -> list[dict]:
    """Run a mixed bag of paperclip plans in parallel, dedup, rank-fuse.

    Each `plan` is one of:
        {"op": "search", "query": "...", "limit": 15, ...search-kwargs}
        {"op": "lookup", "field": "doi"|"author"|..., "value": "...", "limit": 25}

    For pure-search plans, prefer `searches()` — one round-trip, native merge.
    `fanout` is for *mixed* shapes (e.g. an author lookup AND a topic search).

    Returns RRF-merged Paper dicts with `rrf_score` + `rank` fields added.
    """
    plans = list(plans)
    if not plans:
        return []

    async def _run(plan: dict) -> list[dict]:
        op = plan.get("op")
        if op == "search":
            kw = {k: v for k, v in plan.items() if k not in {"op", "query"}}
            return await search(plan.get("query") or "", **kw)
        if op == "lookup":
            return await lookup(
                plan.get("field") or "",
                plan.get("value") or "",
                limit=plan.get("limit", 25),
            )
        log.warning("paperclip.fanout: unknown op %r — skipping", op)
        return []

    _fanout_t0 = time.monotonic()
    sublists = await asyncio.gather(*[_run(p) for p in plans], return_exceptions=False)

    per_plan_counts = [len(s) for s in sublists]
    raw_total = sum(per_plan_counts)

    # Reciprocal Rank Fusion (k=60 is standard) across sublists.
    K = 60
    scores: dict[str, float] = {}
    best: dict[str, dict] = {}
    for sub in sublists:
        for rank, p in enumerate(sub):
            key = _dedup_key(p)
            scores[key] = scores.get(key, 0.0) + 1.0 / (K + rank + 1)
            current = best.get(key)
            if current is None or len(p.get("abstract") or "") > len(current.get("abstract") or ""):
                best[key] = p

    ranked = sorted(best.items(), key=lambda kv: scores[kv[0]], reverse=True)
    out = []
    for i, (key, paper) in enumerate(ranked):
        paper = dict(paper)
        paper["rrf_score"] = scores[key]
        paper["rank"] = i + 1
        out.append(paper)

    elapsed_ms = int((time.monotonic() - _fanout_t0) * 1000)
    # Single line per fanout summarizing all plans + the deduped merged
    # count. Look for it in backend logs / tmux to confirm paperclip
    # actually returned papers (vs the agent hallucinating them).
    log.info(
        "paperclip.fanout plans=%d per_plan=%s raw_total=%d merged=%d %dms",
        len(plans), per_plan_counts, raw_total, len(out), elapsed_ms,
    )
    return out


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    async def _main() -> None:
        print("paperclip available:", paperclip_available())

        print("\n[search w/ ranking=bm25 + metadata]")
        rows = await search("CSRNet", limit=5, ranking="bm25", metadata=True)
        for r in rows:
            print(f"  ({r['year']}) [{r['venue']}] {r['title'][:80]} | {r['authors'][:2]}")

        print("\n[searches: 3 queries server-side, native merge]")
        h = await searches([
            "AAV gene therapy delivery",
            "lipid nanoparticle delivery",
            "in vivo mRNA delivery",
        ], limit=5)
        print(f"  result_id: {h.result_id}  papers: {len(h.papers)}")
        for p in h.papers[:5]:
            print(f"   - ({p['year']}) {p['title'][:80]}")

        if h:
            print("\n[filter the searches result by a narrower question]")
            kept = await filter_results(h, "AAV delivery to muscle tissue")
            print(f"  after filter: {len(kept)}")
            for p in kept[:3]:
                print(f"   - {p['title'][:80]}")

        print("\n[fanout: lookup-author + topical search]")
        rows = await fanout([
            {"op": "search", "query": "oracle separation BQP polynomial hierarchy", "limit": 10},
            {"op": "lookup", "field": "author", "value": "lance fortnow", "limit": 10},
        ])
        for r in rows[:5]:
            print(f"  rrf={r['rrf_score']:.3f} ({r['year']}) {r['doi'] or r['arxiv_id'] or '-'} | {r['title'][:80]}")

        err = last_error()
        if err:
            print(f"\nlast error: {err}")

    asyncio.run(_main())
