"""
routes/research.py — External research API.

Exposes Noteweave's core research capabilities as plain REST endpoints.
Used by AI coding agents (Cursor, Claude Code, Windsurf, Zed) via the
noteweave-skills package.

All endpoints:
    - Require Bearer token (JWT or nw_ext_*)        → require_auth
    - Check user token quota                         → check_quota
    - Enforce per-user rate limits                   → check_rate_limit
    - Enqueue work onto the RQ worker pool           → same workers as the pipeline
    - Poll Redis for the result (with timeout)       → _poll_result

Endpoints:
    POST /research/search_papers
    POST /research/fetch_paper_pdf
    GET  /research/download_paper   ← streams actual PDF binary to client
    POST /research/deep_analyze_paper
    POST /research/deep_analyze_batch
    POST /research/search_datasets
    POST /research/write_instructions
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid

logger = logging.getLogger(__name__)
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from core.database import check_quota
from core.rate_limit import RateLimitExceeded, check_rate_limit
from routes._deps import require_auth

router = APIRouter(prefix="/research", tags=["research"])

# How long (seconds) the HTTP request waits for the RQ job to finish.
# Heavy jobs (deep_analyze, write_instructions) can take 60-120s.
_POLL_TIMEOUT = int(os.environ.get("NW_API_POLL_TIMEOUT", "180"))
_POLL_INTERVAL = 0.5  # seconds between Redis checks


# ---------------------------------------------------------------------------
# RQ helpers
# ---------------------------------------------------------------------------

def _get_queue():
    from rq import Queue
    from core.redis_client import get_redis_sync
    queue_name = os.environ.get("NW_QUEUE", "noteweave")
    return Queue(queue_name, connection=get_redis_sync())


def _result_key(job_id: str) -> str:
    return f"research:result:{job_id}"


async def _enqueue_and_poll(
    func_path: str,
    kwargs: dict,
    job_timeout: str = "5m",
) -> dict:
    """Enqueue an RQ job, then poll Redis until the result key appears or timeout."""
    job_id = str(uuid.uuid4())
    kwargs["job_id"] = job_id

    q = _get_queue()
    q.enqueue(func_path, job_timeout=job_timeout, kwargs=kwargs)

    from core.redis_client import get_redis
    r = await get_redis()

    elapsed = 0.0
    while elapsed < _POLL_TIMEOUT:
        raw = await r.get(_result_key(job_id))
        if raw:
            return json.loads(raw)
        await asyncio.sleep(_POLL_INTERVAL)
        elapsed += _POLL_INTERVAL

    raise HTTPException(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        detail=f"Job did not complete within {_POLL_TIMEOUT}s. Try again.",
    )


async def _preflight(user_id: str, endpoint: str) -> None:
    """Quota check + rate limit check. Raises HTTPException on failure."""
    if not await check_quota(user_id):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Token quota exhausted. Upgrade your plan at noteweave.io/settings.",
        )
    try:
        await check_rate_limit(user_id, endpoint)
    except RateLimitExceeded as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(e),
            headers={"Retry-After": str(e.retry_after)},
        )


def _unwrap(result: dict) -> dict:
    """Raise HTTPException if job returned an error, otherwise return data."""
    if result.get("status") == "error":
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=result.get("error", "Job failed"),
        )
    return result["data"]


# ---------------------------------------------------------------------------
# POST /research/search_papers
# ---------------------------------------------------------------------------

class SearchPapersRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="Free-text research query")
    pill: str = Field(
        default="general",
        description=(
            "Research domain key for provider routing. Options: general, "
            "artificial_intelligence, computer_science, data_science, "
            "molecular_cellular_biology, systems_biology, neuroscience_cognition, "
            "cancer_oncology, clinical_medicine, mental_health, public_health, "
            "pharmacology_drug_development, physics, astronomy_astrophysics, "
            "chemistry, materials_science, mathematics, statistics, "
            "economics_finance, social_sciences, psychology_behavior."
        ),
    )
    per_provider: int = Field(default=10, ge=1, le=50, description="Max results per provider")
    year_from: Optional[int] = Field(default=None, ge=1900, le=2100)
    year_to: Optional[int] = Field(default=None, ge=1900, le=2100)
    sort: str = Field(
        default="relevance",
        description="relevance | latest | top_cited | new",
    )
    providers: Optional[str] = Field(
        default=None,
        description="Comma-separated provider whitelist e.g. 'arxiv,s2,openalex'. Empty = all.",
    )
    venue: Optional[str] = Field(
        default=None,
        max_length=200,
        description=(
            "Conference or journal name to bias results toward "
            "(e.g. 'NeurIPS', 'CVPR 2023', 'Nature Medicine'). "
            "When set, S2 runs first with a boosted result cap before other providers."
        ),
    )

    @field_validator("sort")
    @classmethod
    def validate_sort(cls, v: str) -> str:
        allowed = {"relevance", "latest", "top_cited", "new"}
        if v not in allowed:
            raise ValueError(f"sort must be one of {allowed}")
        return v


class PaperResult(BaseModel):
    title: str
    authors: list[str]
    year: Optional[int]
    abstract: str
    arxiv_id: Optional[str]
    doi: Optional[str]
    url: Optional[str]
    pdf_url: Optional[str]
    source: Optional[str]
    citation_count: int
    venue: Optional[str] = Field(
        default=None,
        description="Journal or conference name (S2, OpenAlex, PubMed). None for arXiv preprints.",
    )
    rank: Optional[int] = Field(
        default=None,
        description="1-based relevance rank assigned by GPT-5-nano reranker. Lower = more relevant.",
    )


class SearchPapersResponse(BaseModel):
    papers: list[PaperResult]
    total: int
    providers: dict[str, int] = Field(
        default_factory=dict,
        description="How many papers came from each provider (e.g. {'arxiv': 8, 's2': 6}).",
    )


@router.post("/search_papers", response_model=SearchPapersResponse)
async def search_papers(
    body: SearchPapersRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Search academic papers across arXiv, Semantic Scholar, OpenAlex, PubMed,
    bioRxiv, medRxiv, ChemRxiv, HuggingFace, ClinicalTrials, and more.

    Results are fusion-searched across up to 12 providers, deduplicated,
    and reranked by relevance to the query.
    """
    await _preflight(auth["user_id"], "search_papers")

    providers_filter = (
        [p.strip() for p in body.providers.split(",") if p.strip()]
        if body.providers else None
    )

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_search_papers",
        kwargs={
            "user_id": auth["user_id"],
            "query": body.query,
            "pill": body.pill,
            "per_provider": body.per_provider,
            "year_from": body.year_from,
            "year_to": body.year_to,
            "sort": body.sort,
            "providers_filter": providers_filter,
            "venue": body.venue or None,
        },
        job_timeout="2m",
    )
    data = _unwrap(result)
    return SearchPapersResponse(
        papers=[PaperResult(**p) for p in data["papers"]],
        total=data["total"],
        providers=data.get("providers", {}),
    )


# ---------------------------------------------------------------------------
# POST /research/search_papers_v2  (paperclip + Tavily venue fallback)
# ---------------------------------------------------------------------------

class SearchPapersV2Request(BaseModel):
    query: str = Field(..., min_length=1, max_length=500,
                       description="Natural-language research query. The router parses intent and emits parallel paperclip plans (search/lookup) + web-search fallback for CS/AI venues.")
    pill: str = Field(default="general",
                      description="Research domain pill (informational only).")
    limit: int = Field(default=15, ge=1, le=50,
                       description="Max papers per paperclip plan.")


class SearchPapersV2Response(BaseModel):
    papers: list[PaperResult]
    total: int
    providers: dict[str, int] = Field(default_factory=dict)
    rationale: Optional[str] = Field(default=None,
        description="One-line explanation of how the router decomposed the query.")


@router.post("/search_papers_v2", response_model=SearchPapersV2Response)
async def search_papers_v2(
    body: SearchPapersV2Request,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Search academic papers via paperclip (gxl.ai) — a hybrid BM25 + vector
    engine over ~11M biomedical + arXiv full-text papers and ~150M OpenAlex
    abstracts.

    An LLM router decomposes the natural-language query into parallel plans:
      - paperclip search (with optional source / author / journal / year /
        since / sort / ranking / metadata filters)
      - paperclip lookup (DOI / PMID / arxiv id / author / title / journal)
      - Tavily web search (only when the query names a CS/AI conference
        like NeurIPS / ACL / ICML / ICLR / CVPR / EMNLP / AAAI / KDD — paperclip
        doesn't index those venues by name)

    Results are merged + deduped. Title / authors / year / venue are
    guaranteed when the source supplied them.
    """
    await _preflight(auth["user_id"], "search_papers_v2")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_search_papers_v2",
        kwargs={
            "user_id": auth["user_id"],
            "query": body.query,
            "pill": body.pill,
            "limit": body.limit,
        },
        job_timeout="2m",
    )
    data = _unwrap(result)

    # The v2 job emits papers with our internal field set; the public
    # PaperResult schema is a subset, so drop unknown keys.
    public_keys = set(PaperResult.model_fields.keys())
    cleaned = [
        {k: v for k, v in p.items() if k in public_keys}
        for p in data.get("papers", [])
    ]
    return SearchPapersV2Response(
        papers=[PaperResult(**p) for p in cleaned],
        total=data.get("total", len(cleaned)),
        providers=data.get("providers", {}),
        rationale=data.get("rationale"),
    )


# ---------------------------------------------------------------------------
# POST /research/fetch_paper_pdf
# ---------------------------------------------------------------------------

class FetchPaperRequest(BaseModel):
    arxiv_id: Optional[str] = Field(default=None, description="arXiv ID e.g. '2307.09288'")
    doi: Optional[str] = Field(default=None, description="DOI e.g. '10.1145/3292500.3330681'")
    pdf_url: Optional[str] = Field(default=None, description="Direct PDF URL")
    title: Optional[str] = Field(default=None, max_length=500)
    url: Optional[str] = Field(default=None, description="Paper landing page URL")

    @field_validator("arxiv_id", "doi", "pdf_url", "title", "url", mode="before")
    @classmethod
    def at_least_one(cls, v: Any) -> Any:
        return v

    def model_post_init(self, __context: Any) -> None:
        if not any([self.arxiv_id, self.doi, self.pdf_url, self.title, self.url]):
            raise ValueError("Provide at least one of: arxiv_id, doi, pdf_url, title, url")


class FetchPaperResponse(BaseModel):
    title: str
    text: str
    arxiv_id: Optional[str]
    doi: Optional[str]
    pdf_url: Optional[str]
    cached: bool
    chars: int


@router.post("/fetch_paper_pdf", response_model=FetchPaperResponse)
async def fetch_paper_pdf(
    body: FetchPaperRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Download a paper's PDF and return its full extracted text.
    Results are cached server-side — repeat calls for the same paper are instant.
    Pass the returned `text` to `deep_analyze_paper` for E3 analysis.
    """
    await _preflight(auth["user_id"], "fetch_paper_pdf")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_fetch_paper_pdf",
        kwargs={
            "user_id": auth["user_id"],
            "arxiv_id": body.arxiv_id,
            "doi": body.doi,
            "pdf_url": body.pdf_url,
            "title": body.title,
            "url": body.url,
        },
        job_timeout="3m",
    )
    data = _unwrap(result)
    return FetchPaperResponse(**data)


# ---------------------------------------------------------------------------
# GET /research/download_paper
# ---------------------------------------------------------------------------

@router.get("/download_paper")
async def download_paper(
    auth: Annotated[dict, Depends(require_auth)],
    arxiv_id: Optional[str] = Query(default=None, description="arXiv ID e.g. '2511.16825'"),
    doi: Optional[str] = Query(default=None, description="DOI e.g. '10.1145/3292500.3330681'"),
    pdf_url: Optional[str] = Query(default=None, description="Direct PDF URL"),
    title: Optional[str] = Query(default=None, max_length=500, description="Paper title"),
    url: Optional[str] = Query(default=None, description="Paper landing page URL"),
):
    """
    Download a paper's PDF binary directly to your machine.

    Fetches and caches the PDF server-side (same cache as fetch_paper_pdf),
    then streams the file back as application/pdf with Content-Disposition:
    attachment so `curl -OJ` saves it with the correct filename.

    Usage (agent saves PDF directly to workspace):
        curl -OJ -H "Authorization: Bearer $TOKEN" \\
          "https://api.noteweave.io/research/download_paper?arxiv_id=2511.16825"
    """
    if not any([arxiv_id, doi, pdf_url, title, url]):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide at least one of: arxiv_id, doi, pdf_url, title, url",
        )

    await _preflight(auth["user_id"], "download_paper")

    import functools
    from pathlib import Path
    from services.search.models import Paper, PaperRecord
    from services.search.download_manager import DownloadManager
    from services.search.config import load_config as load_search_config

    # SSRF guard. The user-supplied pdf_url/url is fetched server-side, so
    # without an allowlist any authed user can probe localhost services
    # (Redis, ES, Qdrant), cloud metadata (169.254.169.254), or other
    # internal hosts. Restrict to known paper hosts; reject private IPs.
    _PAPER_HOST_ALLOWLIST = (
        "arxiv.org", "export.arxiv.org",
        "openreview.net",
        "aclanthology.org",
        "proceedings.neurips.cc", "proceedings.mlr.press",
        "papers.nips.cc",
        "biorxiv.org", "www.biorxiv.org",
        "medrxiv.org", "www.medrxiv.org",
        "pubmed.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov",
        "semanticscholar.org", "www.semanticscholar.org", "api.semanticscholar.org",
        "doi.org", "dx.doi.org",
    )

    def _is_safe_url(u: str) -> bool:
        from urllib.parse import urlparse
        import ipaddress, socket
        try:
            p = urlparse(u)
        except Exception:
            return False
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").lower()
        if not host:
            return False
        # Allowlist match (exact or subdomain).
        if not any(host == h or host.endswith("." + h) for h in _PAPER_HOST_ALLOWLIST):
            return False
        # Block private/link-local/loopback even if the hostname resolves there.
        try:
            for info in socket.getaddrinfo(host, None):
                ip = ipaddress.ip_address(info[4][0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                    return False
        except Exception:
            return False
        return True

    def _ensure_pdf() -> Path:
        paper = Paper(
            paper_id=arxiv_id or doi or title or "",
            title=title or "",
            arxiv_id=arxiv_id,
            doi=doi,
            url=url,
            pdf_url=pdf_url,
            abstract="",
            authors=[],
        )
        cfg = load_search_config()
        cfg.downloads.pdf_max_size_mb = 200
        dm = DownloadManager(cfg)
        slug = PaperRecord.slug_from_title(paper.title) if paper.title else (
            arxiv_id or (doi or "").replace("/", "_") or "unknown"
        )
        pdf_path = Path(dm.base_dir) / slug / "paper.pdf"

        if not pdf_path.exists():
            # Try streaming download directly if DownloadManager misses it
            import requests as _req
            candidates = []
            if pdf_url:
                candidates.append(pdf_url)
            if arxiv_id:
                candidates.append(f"https://arxiv.org/pdf/{arxiv_id}.pdf")
            if url and url not in candidates:
                candidates.append(url)

            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            for u in candidates:
                if not _is_safe_url(u):
                    logger.warning("[download_paper] Rejecting non-allowlisted url: %s", u)
                    continue
                try:
                    resp = _req.get(u, stream=True, timeout=120,
                                    headers={"User-Agent": "ResXiv-Bot/1.0"},
                                    allow_redirects=False)
                    if resp.status_code == 200:
                        first = b""
                        with pdf_path.open("wb") as f:
                            for chunk in resp.iter_content(65536):
                                if not first:
                                    first = chunk[:4]
                                f.write(chunk)
                        if first.startswith(b"%PDF"):
                            break
                        pdf_path.unlink(missing_ok=True)
                except Exception:
                    pass

            if not pdf_path.exists():
                # Last resort: use DownloadManager (handles arXiv title search fallback)
                dm.ensure_paper(paper, "api_download")

        return pdf_path

    loop = asyncio.get_event_loop()
    pdf_path = await loop.run_in_executor(None, _ensure_pdf)

    if not pdf_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Could not retrieve PDF for the given identifier. Try providing arxiv_id or pdf_url.",
        )

    # Derive a clean filename: prefer arxiv_id, else slug from title
    if arxiv_id:
        filename = f"{arxiv_id}.pdf"
    elif title:
        slug = "".join(c if c.isalnum() else "_" for c in title.lower())[:60]
        filename = f"{slug}.pdf"
    else:
        filename = "paper.pdf"

    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=filename,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# POST /research/deep_analyze_paper
# ---------------------------------------------------------------------------

class DeepAnalyzeRequest(BaseModel):
    text: str = Field(
        ...,
        min_length=100,
        description="Full paper text from fetch_paper_pdf",
    )
    title: str = Field(default="", max_length=500)
    domain: str = Field(default="auto", description="Domain hint (auto works for most cases)")
    pill: str = Field(
        default="",
        description=(
            "Research domain pill for reviewer persona selection "
            "(e.g. artificial_intelligence, molecular_cellular_biology). "
            "Determines which expert persona reviews the paper."
        ),
    )


class DeepAnalyzeResponse(BaseModel):
    title: str
    review: str
    domain: str
    pill: str


@router.post("/deep_analyze_paper", response_model=DeepAnalyzeResponse)
async def deep_analyze_paper(
    body: DeepAnalyzeRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Run Noteweave's E3 two-pass critic on paper text.

    Uses a domain-specific expert reviewer persona (ML reviewer for AI papers,
    biologist for biology, clinician for medicine, etc.) to produce a
    structured critique covering methodology, novelty, soundness, and impact.

    Get `text` by calling `fetch_paper_pdf` first.
    """
    await _preflight(auth["user_id"], "deep_analyze_paper")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_deep_analyze_paper",
        kwargs={
            "user_id": auth["user_id"],
            "text": body.text,
            "title": body.title,
            "domain": body.domain,
            "pill": body.pill,
        },
        job_timeout="5m",
    )
    data = _unwrap(result)
    return DeepAnalyzeResponse(**data)


# ---------------------------------------------------------------------------
# POST /research/deep_analyze_batch
# ---------------------------------------------------------------------------

class BatchPaperInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    text: str = Field(..., min_length=100, description="Full paper text from fetch_paper_pdf")
    pill: str = Field(default="")
    domain: str = Field(default="auto")


class BatchPaperResult(BaseModel):
    title: str
    review: str
    error: Optional[str] = None


class DeepAnalyzeBatchRequest(BaseModel):
    papers: list[BatchPaperInput] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="List of papers to analyze (max 10)",
    )


class DeepAnalyzeBatchResponse(BaseModel):
    results: list[BatchPaperResult]
    total: int


@router.post("/deep_analyze_batch", response_model=DeepAnalyzeBatchResponse)
async def deep_analyze_batch(
    body: DeepAnalyzeBatchRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Run E3 deep analysis on multiple papers concurrently (max 10).
    More efficient than calling deep_analyze_paper N times in sequence.
    Each paper in the response has a full structured review.
    """
    await _preflight(auth["user_id"], "deep_analyze_batch")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_deep_analyze_batch",
        kwargs={
            "user_id": auth["user_id"],
            "papers": [p.model_dump() for p in body.papers],
        },
        job_timeout="15m",
    )
    data = _unwrap(result)
    return DeepAnalyzeBatchResponse(
        results=[BatchPaperResult(**r) for r in data["results"]],
        total=data["total"],
    )


# ---------------------------------------------------------------------------
# POST /research/search_datasets
# ---------------------------------------------------------------------------

class SearchDatasetsRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=300, description="Dataset search query")


class DatasetResult(BaseModel):
    id: str
    source: str
    title: Optional[str]
    url: Optional[str]
    snippet: Optional[str]


class SearchDatasetsResponse(BaseModel):
    datasets: list[DatasetResult]
    total: int


@router.post("/search_datasets", response_model=SearchDatasetsResponse)
async def search_datasets(
    body: SearchDatasetsRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Search HuggingFace and Kaggle for ML datasets.
    Returns dataset IDs, sources, titles, and description snippets.
    """
    await _preflight(auth["user_id"], "search_datasets")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_search_datasets",
        kwargs={
            "user_id": auth["user_id"],
            "query": body.query,
        },
        job_timeout="1m",
    )
    data = _unwrap(result)
    return SearchDatasetsResponse(
        datasets=[DatasetResult(**d) for d in data["datasets"]],
        total=data["total"],
    )


# ---------------------------------------------------------------------------
# POST /research/write_instructions
# ---------------------------------------------------------------------------

class ResearchBriefInput(BaseModel):
    system_description: str = Field(..., min_length=10, description="What system you're building or improving")
    primary_metric: str = Field(default="performance", description="The metric to optimise")
    current_value: float = Field(default=0.0, description="Current metric value")
    target_value: float = Field(default=0.0, description="Target metric value")
    dataset: str = Field(default="", description="Dataset name")
    tried_so_far: str = Field(default="", description="What approaches have already been tried")
    prior_results: str = Field(default="", description="Results from prior attempts")
    hardware: str = Field(default="1x GPU")
    timeline_days: int = Field(default=14, ge=1, le=365)
    failure_condition: str = Field(default="No improvement")
    current_method: Optional[str] = None
    current_library: Optional[str] = None
    domain: Optional[str] = None
    falsifiable_question: Optional[str] = None


class PaperWithAnalysis(BaseModel):
    title: str = Field(..., min_length=1)
    text: Optional[str] = Field(default=None, description="Full paper text (from fetch_paper_pdf)")
    analysis_text: Optional[str] = Field(
        default=None,
        description="E3 review text (from deep_analyze_paper). Required for at least one paper.",
    )
    abstract: str = Field(default="")
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    citation_count: int = Field(default=0)
    arxiv_id: Optional[str] = None
    url: Optional[str] = None

    @field_validator("analysis_text", "text", mode="before")
    @classmethod
    def empty_to_none(cls, v: Any) -> Any:
        return v or None


class WriteInstructionsRequest(BaseModel):
    brief: ResearchBriefInput
    papers: list[PaperWithAnalysis] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Papers with analysis_text populated (from deep_analyze_paper)",
    )

    def model_post_init(self, __context: Any) -> None:
        if not any(p.analysis_text for p in self.papers):
            raise ValueError(
                "At least one paper must have analysis_text. "
                "Call deep_analyze_paper first to get analysis for each paper."
            )


class WriteInstructionsResponse(BaseModel):
    instructions_md: str = Field(description="Experimental plan in Markdown. Save to instructions.md.")


@router.post("/write_instructions", response_model=WriteInstructionsResponse)
async def write_instructions(
    body: WriteInstructionsRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Generate a step-by-step experimental plan from your research brief + analyzed papers.

    Synthesizes the E3 reviews into an actionable instructions.md that a coding
    agent can follow to implement and run the experiment. Save the returned
    `instructions_md` to your workspace as `instructions.md`.

    Requires at least one paper to have `analysis_text` from `deep_analyze_paper`.
    """
    await _preflight(auth["user_id"], "write_instructions")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_write_instructions",
        kwargs={
            "user_id": auth["user_id"],
            "brief": body.brief.model_dump(),
            "papers": [p.model_dump() for p in body.papers],
        },
        job_timeout="10m",
    )
    data = _unwrap(result)
    return WriteInstructionsResponse(instructions_md=data["instructions_md"])
