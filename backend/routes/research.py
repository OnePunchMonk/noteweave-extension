"""
routes/research.py — External research API.

Exposes Noteweave's core research capabilities as plain REST endpoints.
Used by AI coding agents (Cursor, Claude Code, Windsurf, Zed) and the
"Research-as-a-Service" public SDK.

All endpoints:
    - Require Bearer token (JWT or nw_ext_*)        → require_auth
    - Check user token + per-bucket plan quota       → _preflight
    - Enforce per-user rate limits                   → check_rate_limit
    - Enqueue work onto the RQ worker pool           → same workers as the pipeline
    - Poll Redis for the result (with timeout)       → _enqueue_and_poll

Endpoints:
    POST /research/search             # 1 web_searches credit / call
    POST /research/e3_review          # 1 analyses credit / call
    POST /research/e3_review_batch    # 1 analyses credit / successful paper
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from core.database import check_quota
from core.quota import (
    QuotaExceeded,
    assert_can_run_analysis,
    assert_can_web_search,
)
from core.rate_limit import RateLimitExceeded, check_rate_limit
from routes._deps import require_auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/research", tags=["research"])

# How long (seconds) the HTTP request waits for the RQ job to finish.
# E3 reviews on ~40KB markdown need ~110s pass-2; keep headroom.
_POLL_TIMEOUT = int(os.environ.get("NW_API_POLL_TIMEOUT", "180"))
_POLL_INTERVAL = 0.5  # seconds between Redis checks

# Hard cap on a single uploaded PDF. arXiv papers run 1–10 MB; conference
# proceedings sometimes hit 25 MB; we cap at 50 MB to leave headroom for
# scanned biomed PDFs without letting someone DoS RQ workers with 500 MB
# uploads that pymupdf4llm would chew on for minutes.
_MAX_PDF_BYTES = 50 * 1024 * 1024  # 50 MB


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


async def _preflight(
    user_id: str,
    endpoint: str,
    bucket: Optional[str] = None,
) -> None:
    """Quota check + rate limit check. Raises HTTPException on failure.

    `bucket` selects which per-plan credit bucket this call consumes:
      - "analyses"     → E3 reviews    (users.analyses_limit)
      - "web_searches" → paper search  (users.web_searches_limit)
      - None           → only the token bucket is checked

    Token-bucket check (`check_quota`) is always run. PAYG users + admin
    overrides bypass everything inside `assert_can_*`. Returning a 402 with
    a structured `reason` lets the SDK distinguish "out of E3 credits" from
    "out of tokens" without parsing prose.
    """
    if not await check_quota(user_id):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "reason": "tokens",
                "message": "Token quota exhausted. Upgrade your plan at noteweave.io/settings.",
            },
        )
    if bucket == "analyses":
        try:
            await assert_can_run_analysis(user_id)
        except QuotaExceeded as e:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail={
                    "reason": e.reason,
                    "plan": e.plan,
                    "message": (
                        f"Deep-analysis credits exhausted on plan={e.plan}. "
                        "Upgrade or enable pay-as-you-go at noteweave.io/settings."
                    ),
                },
            )
    elif bucket == "web_searches":
        try:
            await assert_can_web_search(user_id)
        except QuotaExceeded as e:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail={
                    "reason": e.reason,
                    "plan": e.plan,
                    "message": (
                        f"Search credits exhausted on plan={e.plan}. "
                        "Upgrade or enable pay-as-you-go at noteweave.io/settings."
                    ),
                },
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
# Schemas
# ---------------------------------------------------------------------------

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
        description="1-based relevance rank assigned by the reranker. Lower = more relevant.",
    )


class SearchRequest(BaseModel):
    query: str = Field(
        ..., min_length=1, max_length=500,
        description=(
            "Natural-language research query. The router parses intent and "
            "emits parallel paperclip plans (search/lookup) + web-search "
            "fallback for CS/AI venues."
        ),
    )
    pill: str = Field(default="general", description="Research domain pill (informational only).")
    limit: int = Field(default=15, ge=1, le=50, description="Max papers per paperclip plan.")


class SearchResponse(BaseModel):
    papers: list[PaperResult]
    total: int
    providers: dict[str, int] = Field(default_factory=dict)
    rationale: Optional[str] = Field(
        default=None,
        description="One-line explanation of how the router decomposed the query.",
    )


class E3ReviewResponse(BaseModel):
    title: str
    review: str
    domain: str
    pill: str


class E3BatchPaperInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    text: str = Field(..., min_length=100, description="Full paper text")
    pill: str = Field(default="")
    domain: str = Field(default="auto")


class E3BatchPaperResult(BaseModel):
    title: str
    review: str
    error: Optional[str] = None


class E3ReviewBatchRequest(BaseModel):
    papers: list[E3BatchPaperInput] = Field(
        ..., min_length=1, max_length=10,
        description="List of papers to review (max 10).",
    )


class E3ReviewBatchResponse(BaseModel):
    results: list[E3BatchPaperResult]
    total: int


# ---------------------------------------------------------------------------
# POST /research/search
# ---------------------------------------------------------------------------

@router.post("/search", response_model=SearchResponse)
async def search(
    body: SearchRequest,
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
        like NeurIPS / ACL / ICML / ICLR / CVPR / EMNLP / AAAI / KDD —
        paperclip doesn't index those venues by name)

    Results are merged + deduped.

    Consumes 1 `web_searches` credit per successful call. See plan limits at
    noteweave.io/pricing — Free 10/mo, Pro 250/mo, Premium 1000/mo.
    """
    await _preflight(auth["user_id"], "search", bucket="web_searches")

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

    # job emits internal-shape papers; project down to the public PaperResult.
    public_keys = set(PaperResult.model_fields.keys())
    cleaned = [
        {k: v for k, v in p.items() if k in public_keys}
        for p in data.get("papers", [])
    ]
    return SearchResponse(
        papers=[PaperResult(**p) for p in cleaned],
        total=data.get("total", len(cleaned)),
        providers=data.get("providers", {}),
        rationale=data.get("rationale"),
    )


# ---------------------------------------------------------------------------
# POST /research/e3_review
# ---------------------------------------------------------------------------

@router.post("/e3_review", response_model=E3ReviewResponse)
async def e3_review(
    auth: Annotated[dict, Depends(require_auth)],
    file: Optional[UploadFile] = File(
        default=None,
        description="PDF upload (≤ 50 MB). Backend extracts markdown via pymupdf4llm.",
    ),
    text: Optional[str] = Form(
        default=None,
        description=(
            "Pre-extracted paper text (plain text or markdown). Use this when "
            "you already have the text and want to skip the PDF parse step."
        ),
    ),
    title: str = Form(default="", max_length=500),
    domain: str = Form(
        default="auto",
        description="auto | nlp | cv | rl | biology | chemistry | ...",
    ),
    pill: str = Form(
        default="",
        description=(
            "Optional pill key to pick a domain-specific reviewer persona "
            "(e.g. 'artificial_intelligence', 'clinical_medicine'). When set, "
            "Pass 1 of E3 is skipped and Pass 2 uses the matching expert persona."
        ),
    ),
):
    """
    Run Noteweave's E3 two-pass critic on a paper.

    **Input — supply exactly one of:**
      - `file`: a PDF upload (multipart/form-data, ≤ 50 MB). The backend
        extracts markdown with pymupdf4llm — tables, multi-column layouts,
        and figure captions are preserved; figure images themselves are not
        fed to the reviewer (E3 is text-only).
      - `text`: pre-extracted text or markdown (≥ 100 chars). Use this when
        you've already extracted the paper yourself.

    Uses a domain-specific expert reviewer persona (ML reviewer for AI
    papers, biologist for biology, clinician for medicine, etc.) to produce
    a structured critique covering methodology, novelty, soundness, and
    impact.

    Consumes 1 `analyses` credit per successful call. See plan limits at
    noteweave.io/pricing — Free 4/mo, Pro 40/mo, Premium 100/mo.
    """
    if file is None and not text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide either `file` (PDF upload) or `text` (pre-extracted markdown).",
        )
    if file is not None and text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide only one of `file` or `text`, not both.",
        )

    pdf_b64: Optional[str] = None
    if file is not None:
        # Read once into memory — pymupdf4llm wants a file path, so the
        # job will write the bytes to a temp file. Cap upfront so a
        # malicious client can't stream 500 MB through our reverse proxy.
        if file.content_type and "pdf" not in file.content_type.lower():
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"Expected a PDF, got Content-Type={file.content_type!r}.",
            )
        pdf_bytes = await file.read()
        if not pdf_bytes:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Uploaded PDF is empty.",
            )
        if len(pdf_bytes) > _MAX_PDF_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"PDF exceeds {_MAX_PDF_BYTES // (1024*1024)} MB limit.",
            )
        if not pdf_bytes.startswith(b"%PDF"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="File does not look like a PDF (missing %PDF header).",
            )
        # Base64 so it survives JSON serialization through RQ → Redis → worker.
        import base64
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
    elif text is not None and len(text) < 100:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="`text` must be at least 100 characters.",
        )

    # Preflight runs AFTER input validation: rejected calls don't burn
    # a rate-limit slot, but burned validation still doesn't bypass the
    # quota gate (assert_can_run_analysis is the real spend gate).
    await _preflight(auth["user_id"], "e3_review", bucket="analyses")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_deep_analyze_paper",
        kwargs={
            "user_id": auth["user_id"],
            "text": text or "",
            "pdf_b64": pdf_b64,
            "title": title,
            "domain": domain,
            "pill": pill,
        },
        job_timeout="5m",
    )
    data = _unwrap(result)
    return E3ReviewResponse(**data)


# ---------------------------------------------------------------------------
# POST /research/e3_review_batch
# ---------------------------------------------------------------------------

@router.post("/e3_review_batch", response_model=E3ReviewBatchResponse)
async def e3_review_batch(
    body: E3ReviewBatchRequest,
    auth: Annotated[dict, Depends(require_auth)],
):
    """
    Run E3 review on multiple papers concurrently (max 10).

    Consumes 1 `analyses` credit per successfully reviewed paper. Papers
    with `error` set in the response do not count against the quota.
    """
    await _preflight(auth["user_id"], "e3_review_batch", bucket="analyses")

    result = await _enqueue_and_poll(
        "jobs.research_jobs.job_deep_analyze_batch",
        kwargs={
            "user_id": auth["user_id"],
            "papers": [p.model_dump() for p in body.papers],
        },
        job_timeout="15m",
    )
    data = _unwrap(result)
    return E3ReviewBatchResponse(
        results=[E3BatchPaperResult(**r) for r in data["results"]],
        total=data["total"],
    )
