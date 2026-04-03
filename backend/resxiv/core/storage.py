"""
core/storage.py
===============
UUID-based run storage with granular per-stage data.

Each pipeline run gets a unique UUID directory under runs/:

    runs/<uuid>/
    ├── manifest.json           # Run metadata, status, timestamps
    ├── brief.json              # Input research brief
    ├── stages/
    │   ├── 01_search/
    │   │   ├── queries.json
    │   │   ├── raw_candidates.json
    │   │   └── filtered_candidates.json
    │   ├── 02_rerank/
    │   │   └── ranked_papers.json
    │   ├── 03_select/
    │   │   └── selected_papers.json
    │   ├── 04_download/
    │   │   ├── download_manifest.json
    │   │   └── papers/         # symlinks or copies
    │   ├── 05_analysis/
    │   │   ├── <slug>.md       # Per-paper analysis (markdown!)
    │   │   ├── <slug>.json     # Per-paper analysis (structured)
    │   │   └── analysis_summary.json
    │   ├── 06_recommend/
    │   │   ├── trust_ranking.json
    │   │   ├── recommendation.md
    │   │   └── progress.md     # Experiment progress tracker
    │   └── 07_continuation/
    │       ├── continuation_001.md
    │       ├── continuation_002.md
    │       └── state.json      # Continuation state machine
    └── artifacts/
        └── ... (any extra files)

Design:
    - Each stage is a directory with predictable file names
    - Everything is JSON or Markdown — human-readable, git-friendly
    - Manifest tracks stage completion and timestamps
    - Continuation engine can load any prior run's state
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stage definitions
# ---------------------------------------------------------------------------

class Stage:
    """Pipeline stage constants."""
    SEARCH = "01_search"
    RERANK = "02_rerank"
    SELECT = "03_select"
    DOWNLOAD = "04_download"
    ANALYSIS = "05_analysis"
    RECOMMEND = "06_recommend"
    CONTINUATION = "07_continuation"

    ALL = [SEARCH, RERANK, SELECT, DOWNLOAD, ANALYSIS, RECOMMEND, CONTINUATION]


# ---------------------------------------------------------------------------
# Run Manifest — top-level metadata
# ---------------------------------------------------------------------------

@dataclass
class RunManifest:
    """Metadata for a single pipeline run."""
    run_id: str
    created_at: str
    updated_at: str
    status: str = "created"  # created | running | completed | failed | continued
    current_stage: str = ""
    completed_stages: List[str] = field(default_factory=list)
    error: Optional[str] = None
    brief_summary: str = ""
    paper_count: int = 0
    continuation_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RunManifest":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# ---------------------------------------------------------------------------
# RunStorage — filesystem-based run manager
# ---------------------------------------------------------------------------

class RunStorage:
    """
    Manages UUID-based run directories with granular per-stage data.

    All reads and writes go through this class — no direct filesystem
    access from other modules.
    """

    def __init__(self, base_dir: str | Path = "runs"):
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Run lifecycle
    # ------------------------------------------------------------------

    def create_run(self, brief_summary: str = "") -> str:
        """
        Create a new run directory with UUID.

        Returns:
            The run UUID string.
        """
        run_id = str(uuid.uuid4())
        run_dir = self.base_dir / run_id
        run_dir.mkdir(parents=True)

        # Create stage directories
        stages_dir = run_dir / "stages"
        for stage in Stage.ALL:
            (stages_dir / stage).mkdir(parents=True)
        (run_dir / "artifacts").mkdir()

        # Write initial manifest
        now = datetime.now(timezone.utc).isoformat()
        manifest = RunManifest(
            run_id=run_id,
            created_at=now,
            updated_at=now,
            status="created",
            brief_summary=brief_summary,
        )
        self._write_json(run_dir / "manifest.json", manifest.to_dict())

        logger.info("Created run: %s", run_id)
        return run_id

    def get_run_dir(self, run_id: str) -> Path:
        """Get the directory for a run. Raises if not found."""
        run_dir = self.base_dir / run_id
        if not run_dir.exists():
            raise FileNotFoundError(f"Run not found: {run_id}")
        return run_dir

    def get_stage_dir(self, run_id: str, stage: str) -> Path:
        """Get the directory for a specific stage."""
        return self.get_run_dir(run_id) / "stages" / stage

    # ------------------------------------------------------------------
    # Manifest operations
    # ------------------------------------------------------------------

    def get_manifest(self, run_id: str) -> RunManifest:
        """Load the manifest for a run."""
        data = self._read_json(self.get_run_dir(run_id) / "manifest.json")
        return RunManifest.from_dict(data)

    def update_manifest(self, run_id: str, **kwargs) -> RunManifest:
        """Update specific fields of a run's manifest."""
        manifest = self.get_manifest(run_id)
        manifest.updated_at = datetime.now(timezone.utc).isoformat()
        for key, value in kwargs.items():
            if hasattr(manifest, key):
                setattr(manifest, key, value)
        self._write_json(
            self.get_run_dir(run_id) / "manifest.json",
            manifest.to_dict(),
        )
        return manifest

    def mark_stage_complete(self, run_id: str, stage: str) -> None:
        """Mark a stage as completed in the manifest."""
        manifest = self.get_manifest(run_id)
        if stage not in manifest.completed_stages:
            manifest.completed_stages.append(stage)
        manifest.current_stage = stage
        manifest.updated_at = datetime.now(timezone.utc).isoformat()
        self._write_json(
            self.get_run_dir(run_id) / "manifest.json",
            manifest.to_dict(),
        )

    def mark_run_status(self, run_id: str, status: str, error: str = None) -> None:
        """Update run status (running, completed, failed)."""
        updates = {"status": status}
        if error:
            updates["error"] = error
        self.update_manifest(run_id, **updates)

    # ------------------------------------------------------------------
    # Stage data operations
    # ------------------------------------------------------------------

    def save_stage_json(
        self, run_id: str, stage: str, filename: str, data: Any
    ) -> Path:
        """Save JSON data to a stage directory."""
        path = self.get_stage_dir(run_id, stage) / filename
        self._write_json(path, data)
        return path

    def load_stage_json(
        self, run_id: str, stage: str, filename: str
    ) -> Any:
        """Load JSON data from a stage directory."""
        path = self.get_stage_dir(run_id, stage) / filename
        return self._read_json(path)

    def save_stage_markdown(
        self, run_id: str, stage: str, filename: str, content: str
    ) -> Path:
        """Save markdown content to a stage directory."""
        path = self.get_stage_dir(run_id, stage) / filename
        path.write_text(content, encoding="utf-8")
        logger.debug("Saved markdown: %s", path)
        return path

    def load_stage_markdown(
        self, run_id: str, stage: str, filename: str
    ) -> str:
        """Load markdown content from a stage directory."""
        path = self.get_stage_dir(run_id, stage) / filename
        if not path.exists():
            raise FileNotFoundError(f"Markdown not found: {path}")
        return path.read_text(encoding="utf-8")

    def list_stage_files(
        self, run_id: str, stage: str, suffix: str = None
    ) -> List[Path]:
        """List files in a stage directory, optionally filtered by suffix."""
        stage_dir = self.get_stage_dir(run_id, stage)
        files = sorted(stage_dir.iterdir())
        if suffix:
            files = [f for f in files if f.suffix == suffix]
        return files

    # ------------------------------------------------------------------
    # Brief storage
    # ------------------------------------------------------------------

    def save_brief(self, run_id: str, brief_data: Dict[str, Any]) -> Path:
        """Save the research brief for a run."""
        path = self.get_run_dir(run_id) / "brief.json"
        self._write_json(path, brief_data)
        return path

    def load_brief(self, run_id: str) -> Dict[str, Any]:
        """Load the research brief for a run."""
        return self._read_json(self.get_run_dir(run_id) / "brief.json")

    # ------------------------------------------------------------------
    # Run listing / querying
    # ------------------------------------------------------------------

    def list_runs(self) -> List[RunManifest]:
        """List all runs, sorted by creation time (newest first)."""
        runs = []
        for run_dir in sorted(self.base_dir.iterdir(), reverse=True):
            manifest_path = run_dir / "manifest.json"
            if manifest_path.exists():
                try:
                    data = self._read_json(manifest_path)
                    runs.append(RunManifest.from_dict(data))
                except Exception as e:
                    logger.warning("Failed to load manifest for %s: %s", run_dir.name, e)
        return runs

    def get_run_summary(self, run_id: str) -> Dict[str, Any]:
        """
        Get a comprehensive summary of a run for API/UI consumption.

        Returns all available stage data with file listings.
        """
        run_dir = self.get_run_dir(run_id)
        manifest = self.get_manifest(run_id)

        summary = {
            "manifest": manifest.to_dict(),
            "stages": {},
        }

        # Brief
        brief_path = run_dir / "brief.json"
        if brief_path.exists():
            summary["brief"] = self._read_json(brief_path)

        # Each stage
        for stage in Stage.ALL:
            stage_dir = run_dir / "stages" / stage
            if stage_dir.exists():
                files = []
                for f in sorted(stage_dir.iterdir()):
                    if f.is_file():
                        files.append({
                            "name": f.name,
                            "size": f.stat().st_size,
                            "suffix": f.suffix,
                        })
                summary["stages"][stage] = {
                    "completed": stage in manifest.completed_stages,
                    "files": files,
                }

        return summary

    # ------------------------------------------------------------------
    # Continuation support
    # ------------------------------------------------------------------

    def get_next_continuation_number(self, run_id: str) -> int:
        """Get the next continuation number for a run."""
        cont_dir = self.get_stage_dir(run_id, Stage.CONTINUATION)
        existing = [
            f for f in cont_dir.iterdir()
            if f.name.startswith("continuation_") and f.suffix == ".md"
        ]
        return len(existing) + 1

    def save_continuation(
        self, run_id: str, content: str, number: int = None
    ) -> Path:
        """Save a continuation markdown."""
        if number is None:
            number = self.get_next_continuation_number(run_id)
        filename = f"continuation_{number:03d}.md"
        return self.save_stage_markdown(
            run_id, Stage.CONTINUATION, filename, content
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _write_json(self, path: Path, data: Any) -> None:
        """Write JSON to disk with pretty formatting."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, default=str)
        logger.debug("Saved JSON: %s", path)

    def _read_json(self, path: Path) -> Any:
        """Read JSON from disk."""
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")
        with open(path, encoding="utf-8") as f:
            return json.load(f)
