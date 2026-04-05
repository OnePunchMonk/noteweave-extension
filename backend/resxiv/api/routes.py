"""
api/routes.py
=============
FastAPI route definitions — all endpoints.

Endpoints are grouped into routers:
    /runs           — run lifecycle + listing
    /runs/{id}/...  — per-run stage data
    /health         — readiness probe

Each endpoint receives dependencies (storage, config, token) via Depends().
No business logic lives here — routes only marshal data and delegate.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .deps import (
    get_config,
    get_continuation_llm,
    get_storage,
    verify_token,
    verify_token_with_runs,
)

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════
# Request / Response schemas
# ═══════════════════════════════════════════════════════════════════════════

class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "1.0.0"


class RunSummary(BaseModel):
    run_id: str
    created_at: str
    updated_at: str
    status: str
    current_stage: str = ""
    completed_stages: List[str] = []
    brief_summary: str = ""
    paper_count: int = 0
    continuation_count: int = 0
    error: Optional[str] = None


class RunListResponse(BaseModel):
    runs: List[RunSummary]
    total: int


class StageFileInfo(BaseModel):
    name: str
    size: int
    suffix: str


class StageInfo(BaseModel):
    completed: bool
    files: List[StageFileInfo]


class RunDetailResponse(BaseModel):
    manifest: RunSummary
    brief: Optional[Dict[str, Any]] = None
    stages: Dict[str, StageInfo]


class FileContentResponse(BaseModel):
    filename: str
    content_type: str  # "json" | "markdown" | "text"
    content: Any       # parsed JSON or raw text string


class NewRunRequest(BaseModel):
    system_description: str = Field(..., description="One-sentence system description")
    primary_metric: str = Field(..., description="Metric name (e.g. F1, mAP)")
    current_value: float = Field(..., description="Current metric value")
    target_value: float = Field(..., description="Target metric value")
    dataset: str = Field(..., description="Dataset / benchmark name")
    tried_so_far: str = Field("", description="What has been tried so far")
    prior_results: str = Field("", description="Results from prior attempts")
    hardware: str = Field("", description="Available hardware")
    timeline_days: int = Field(14, description="Available timeline in days")
    failure_condition: str = Field("", description="When to consider the approach failed")
    current_method: str = Field("", description="Current method name")
    current_library: str = Field("", description="Current library / framework")
    domain: str = Field("", description="Research domain")


class NewRunResponse(BaseModel):
    run_id: str
    status: str
    message: str


class ContinueRunRequest(BaseModel):
    brief_override: Optional[str] = Field(None, description="Override brief text")


class ContinueRunResponse(BaseModel):
    run_id: str
    continuation_number: int
    decision: str
    message: str


class TokenInfoResponse(BaseModel):
    max_runs: int
    used_runs: int
    remaining_runs: int
    created_at: str
    description: str


# ═══════════════════════════════════════════════════════════════════════════
# Routers
# ═══════════════════════════════════════════════════════════════════════════

health_router = APIRouter(tags=["Health"])
runs_router = APIRouter(prefix="/runs", tags=["Runs"])
auth_router = APIRouter(prefix="/auth", tags=["Auth"])


# ───────────────────────────────────────────────────────────────────────────
# Health
# ───────────────────────────────────────────────────────────────────────────

@health_router.get("/health", response_model=HealthResponse)
async def health():
    """Readiness probe."""
    return HealthResponse()


# ───────────────────────────────────────────────────────────────────────────
# Auth — token info (read-only)
# ───────────────────────────────────────────────────────────────────────────

@auth_router.get("/token/info", response_model=TokenInfoResponse)
async def token_info(token: str = Depends(verify_token)):
    """Get information about the authenticated token."""
    from auth.token_manager import get_token_info
    info = get_token_info(token)
    if not info:
        raise HTTPException(status_code=404, detail="Token not found")
    return TokenInfoResponse(
        max_runs=info["max_runs"],
        used_runs=info["used_runs"],
        remaining_runs=info["remaining_runs"],
        created_at=info["created_at"],
        description=info["description"],
    )


# ───────────────────────────────────────────────────────────────────────────
# Runs — list & create
# ───────────────────────────────────────────────────────────────────────────

@runs_router.get("", response_model=RunListResponse)
async def list_runs(
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """List all pipeline runs, sorted newest first."""
    all_runs = storage.list_runs()
    total = len(all_runs)
    page = all_runs[offset : offset + limit]
    return RunListResponse(
        runs=[
            RunSummary(
                run_id=m.run_id,
                created_at=m.created_at,
                updated_at=m.updated_at,
                status=m.status,
                current_stage=m.current_stage,
                completed_stages=m.completed_stages,
                brief_summary=m.brief_summary,
                paper_count=m.paper_count,
                continuation_count=m.continuation_count,
                error=m.error,
            )
            for m in page
        ],
        total=total,
    )


@runs_router.get("/{run_id}", response_model=RunDetailResponse)
async def get_run(
    run_id: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """Get detailed information about a single run (all stages)."""
    try:
        summary = storage.get_run_summary(run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    # Convert stages to typed response
    stages = {}
    for stage_name, stage_data in summary.get("stages", {}).items():
        stages[stage_name] = StageInfo(
            completed=stage_data["completed"],
            files=[StageFileInfo(**f) for f in stage_data["files"]],
        )

    manifest_data = summary["manifest"]
    return RunDetailResponse(
        manifest=RunSummary(**manifest_data),
        brief=summary.get("brief"),
        stages=stages,
    )


@runs_router.post("", response_model=NewRunResponse, status_code=201)
async def create_run(
    req: NewRunRequest,
    token: str = Depends(verify_token_with_runs),
    storage=Depends(get_storage),
    config=Depends(get_config),
):
    """
    Create a new pipeline run and spawn the pipeline as a detached subprocess.

    Returns INSTANTLY — the pipeline runs in a separate process and survives
    even if uvicorn or Streamlit restarts.
    Consumes one run from the token's quota.
    Poll GET /runs/{id} for real-time progress.
    """
    from auth.token_manager import consume_run

    # Consume a run from the token
    if not consume_run(token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Failed to consume run from token",
        )

    # Create the run in storage
    brief_summary = req.system_description[:120]
    run_id = storage.create_run(brief_summary=brief_summary)

    # Save the brief
    brief_dict = req.model_dump()
    storage.save_brief(run_id, brief_dict)

    # Spawn detached subprocess — survives uvicorn restart
    _spawn_pipeline_subprocess(run_id)

    return NewRunResponse(
        run_id=run_id,
        status="created",
        message="Pipeline run created. Poll GET /runs/{run_id} for progress.",
    )


# ───────────────────────────────────────────────────────────────────────────
# Runs — per-stage data
# ───────────────────────────────────────────────────────────────────────────

@runs_router.get("/{run_id}/stages")
async def list_stages(
    run_id: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """List all stages and their completion status for a run."""
    try:
        summary = storage.get_run_summary(run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    stages = {}
    for stage_name, stage_data in summary.get("stages", {}).items():
        stages[stage_name] = {
            "completed": stage_data["completed"],
            "file_count": len(stage_data["files"]),
            "files": [f["name"] for f in stage_data["files"]],
        }
    return {"run_id": run_id, "stages": stages}


@runs_router.get("/{run_id}/stages/{stage}")
async def get_stage(
    run_id: str,
    stage: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """Get file listing for a specific stage."""
    from resxiv.core.storage import Stage

    if stage not in Stage.ALL:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid stage: {stage}. Valid stages: {Stage.ALL}",
        )

    try:
        files = storage.list_stage_files(run_id, stage)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    return {
        "run_id": run_id,
        "stage": stage,
        "files": [
            {
                "name": f.name,
                "size": f.stat().st_size,
                "suffix": f.suffix,
            }
            for f in files
            if f.is_file()
        ],
    }


@runs_router.get("/{run_id}/stages/{stage}/{filename}")
async def get_stage_file(
    run_id: str,
    stage: str,
    filename: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """
    Retrieve a specific file from a stage.

    JSON files are returned parsed; Markdown/text files as raw strings.
    """
    from resxiv.core.storage import Stage

    if stage not in Stage.ALL:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid stage: {stage}. Valid stages: {Stage.ALL}",
        )

    try:
        stage_dir = storage.get_stage_dir(run_id, stage)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    file_path = stage_dir / filename
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"File not found: {stage}/{filename}",
        )

    # Determine content type and read
    suffix = file_path.suffix.lower()
    if suffix == ".json":
        import json
        content = json.loads(file_path.read_text(encoding="utf-8"))
        content_type = "json"
    elif suffix in (".md", ".markdown"):
        content = file_path.read_text(encoding="utf-8")
        content_type = "markdown"
    else:
        content = file_path.read_text(encoding="utf-8")
        content_type = "text"

    return FileContentResponse(
        filename=filename,
        content_type=content_type,
        content=content,
    )


# ───────────────────────────────────────────────────────────────────────────
# Runs — pipeline log
# ───────────────────────────────────────────────────────────────────────────

@runs_router.get("/{run_id}/log")
async def get_pipeline_log(
    run_id: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """Get the pipeline log for a run."""
    run_dir = storage.base_dir / run_id
    if not run_dir.exists():
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
    log_path = run_dir / "pipeline.log"
    if log_path.exists():
        return {"run_id": run_id, "log": log_path.read_text(encoding="utf-8")}
    return {"run_id": run_id, "log": ""}


# ───────────────────────────────────────────────────────────────────────────
# Runs — PDF serving
# ───────────────────────────────────────────────────────────────────────────

@runs_router.get("/{run_id}/pdf/{slug}")
async def get_pdf(
    run_id: str,
    slug: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
    config=Depends(get_config),
):
    """Serve a downloaded PDF by slug for in-app preview."""
    # Validate run exists
    run_dir = storage.base_dir / run_id
    if not run_dir.exists():
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    # Look for the PDF in the downloads directory
    downloads_base = Path(config.downloads.base_dir)
    if not downloads_base.is_absolute():
        downloads_base = Path(storage.base_dir).parent / downloads_base

    pdf_path = downloads_base / slug / "paper.pdf"
    if not pdf_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"PDF not found for: {slug}",
        )

    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=f"{slug}.pdf",
    )


# ───────────────────────────────────────────────────────────────────────────
# Runs — brief
# ───────────────────────────────────────────────────────────────────────────

@runs_router.get("/{run_id}/brief")
async def get_brief(
    run_id: str,
    token: str = Depends(verify_token),
    storage=Depends(get_storage),
):
    """Get the research brief for a run."""
    try:
        brief = storage.load_brief(run_id)
        return {"run_id": run_id, "brief": brief}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Brief not found for this run")


# ───────────────────────────────────────────────────────────────────────────
# Continuation
# ───────────────────────────────────────────────────────────────────────────

@runs_router.post("/{run_id}/continue", response_model=ContinueRunResponse)
async def continue_run(
    run_id: str,
    req: ContinueRunRequest = ContinueRunRequest(),
    token: str = Depends(verify_token_with_runs),
    storage=Depends(get_storage),
):
    """
    Generate a continuation for an existing run.

    The LLM evaluates progress.md and decides the next step.
    Consumes one run from the token's quota.
    """
    from auth.token_manager import consume_run
    from continuation.engine import ContinuationEngine

    # Verify run exists
    try:
        storage.get_manifest(run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    # Consume a run
    if not consume_run(token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Failed to consume run from token",
        )

    # Build continuation engine
    llm = get_continuation_llm()
    engine = ContinuationEngine(llm)

    result = engine.continue_from_run(
        run_storage=storage,
        run_id=run_id,
        brief_text=req.brief_override or "",
    )

    if "error" in result:
        raise HTTPException(
            status_code=500,
            detail=f"Continuation failed: {result['error']}",
        )

    # Update run status
    storage.mark_run_status(run_id, "continued")

    return ContinueRunResponse(
        run_id=run_id,
        continuation_number=result.get("continuation_number", 0),
        decision=result.get("decision", "unknown"),
        message="Continuation generated successfully.",
    )


# ═══════════════════════════════════════════════════════════════════════════
# Subprocess pipeline launcher
# ═══════════════════════════════════════════════════════════════════════════

def _spawn_pipeline_subprocess(run_id: str) -> None:
    """
    Spawn the pipeline as a fully detached subprocess.

    The subprocess runs api/run_pipeline.py which:
      - Updates RunStorage at each stage (real-time progress)
      - Survives uvicorn/Streamlit restarts
      - Logs to runs/<uuid>/pipeline.log
    """
    import subprocess
    import sys

    project_root = Path(__file__).parent.parent.resolve()
    runner_script = project_root / "api" / "run_pipeline.py"
    log_path = project_root / "runs" / run_id / "pipeline.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    log_file = open(log_path, "w")

    proc = subprocess.Popen(
        [sys.executable, str(runner_script), run_id],
        cwd=str(project_root),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # Fully detach from parent process
    )

    logger.info(
        "Spawned pipeline subprocess PID=%d for run %s (log: %s)",
        proc.pid, run_id, log_path,
    )
