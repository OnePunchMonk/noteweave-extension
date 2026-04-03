"""
core/workspace.py — Workspace scanner + persistent context memory.

Each workspace has a .noteweave/ directory with:
  context_plan.md          — Planner output (ResearchBrief, requirements)
  context_hypothesis.md    — Papers found, idea, instructions.md
  context_coding.md        — BFTS results, metrics, code paths
  context_draft.md         — Draft sections written so far
  context_review.md        — Review feedback, cycle decisions
  session_YYYYMMDD_HHMMSS.md — Full session log

On startup, the workspace is scanned for existing files and context MDs
are loaded to give agents full awareness of prior work.
"""
from __future__ import annotations

import json
import os
import glob
from datetime import datetime
from pathlib import Path


NOTEWEAVE_DIR = ".noteweave"
CONTEXT_FILES = {
    "plan": "context_plan.md",
    "hypothesis": "context_hypothesis.md",
    "coding": "context_coding.md",
    "draft": "context_draft.md",
    "review": "context_review.md",
}


class WorkspaceContext:
    """Manages persistent context for a workspace."""

    def __init__(self, workspace_path: str) -> None:
        self.workspace = Path(workspace_path)
        self.nw_dir = self.workspace / NOTEWEAVE_DIR
        self.nw_dir.mkdir(parents=True, exist_ok=True)
        self._session_log = self.nw_dir / f"session_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"

    # ── Scan workspace ────────────────────────────────────────────────────────

    def scan(self) -> dict:
        """Scan workspace for existing files and context. Returns summary dict."""
        summary = {
            "workspace": str(self.workspace),
            "has_prior_context": False,
            "stages_completed": [],
            "files": {},
            "context": {},
        }

        # Check which stage contexts exist
        for stage, filename in CONTEXT_FILES.items():
            path = self.nw_dir / filename
            if path.is_file():
                content = path.read_text(errors="ignore")
                if content.strip():
                    summary["stages_completed"].append(stage)
                    summary["context"][stage] = content
                    summary["has_prior_context"] = True

        # Scan for key file types
        summary["files"]["python"] = self._find_files("**/*.py", exclude_dirs={".noteweave", "__pycache__", ".venv", "node_modules"})
        summary["files"]["json"] = self._find_files("**/*.json", exclude_dirs={".noteweave", "__pycache__"})
        summary["files"]["markdown"] = self._find_files("**/*.md", exclude_dirs={".noteweave"})
        summary["files"]["plots"] = self._find_files("**/*.png") + self._find_files("**/*.jpg")
        summary["files"]["latex"] = self._find_files("**/*.tex")
        summary["files"]["data"] = self._find_files("**/*.csv") + self._find_files("**/*.npy")
        summary["files"]["configs"] = self._find_files("**/*.yaml") + self._find_files("**/*.yml")

        # Look for specific noteweave artifacts
        summary["files"]["ideas"] = self._find_files("**/idea.json") + self._find_files("**/ideas.json")
        summary["files"]["results"] = self._find_files("**/results.json")
        summary["files"]["instructions"] = self._find_files("**/instructions.md")

        return summary

    def scan_summary_text(self) -> str:
        """Human-readable scan summary for display and prompt injection."""
        info = self.scan()

        lines = [f"## Workspace: {info['workspace']}\n"]

        if info["has_prior_context"]:
            lines.append(f"**Prior work found:** stages completed: {', '.join(info['stages_completed'])}\n")
        else:
            lines.append("**Fresh workspace** — no prior NoteWeave work found.\n")

        # File counts
        file_counts = {k: len(v) for k, v in info["files"].items() if v}
        if file_counts:
            lines.append("### Files found:")
            for category, count in file_counts.items():
                files_preview = ", ".join(info["files"][category][:5])
                more = f" (+{count - 5} more)" if count > 5 else ""
                lines.append(f"- **{category}** ({count}): {files_preview}{more}")
            lines.append("")

        return "\n".join(lines)

    # ── Read/write context per stage ──────────────────────────────────────────

    def read_context(self, stage: str) -> str:
        """Read the context MD for a stage. Returns empty string if not found."""
        filename = CONTEXT_FILES.get(stage)
        if not filename:
            return ""
        path = self.nw_dir / filename
        if path.is_file():
            return path.read_text(errors="ignore")
        return ""

    def write_context(self, stage: str, content: str) -> None:
        """Write/overwrite the context MD for a stage."""
        filename = CONTEXT_FILES.get(stage)
        if not filename:
            return
        path = self.nw_dir / filename
        # Add timestamp header
        header = f"<!-- Updated: {datetime.now().isoformat()} -->\n"
        path.write_text(header + content, encoding="utf-8")

    def append_context(self, stage: str, section: str, content: str) -> None:
        """Append a section to a stage's context MD without overwriting."""
        filename = CONTEXT_FILES.get(stage)
        if not filename:
            return
        path = self.nw_dir / filename
        timestamp = datetime.now().strftime("%H:%M:%S")
        block = f"\n\n## {section} ({timestamp})\n{content}\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(block)

    def read_all_context(self) -> str:
        """Read ALL stage contexts concatenated — for full pipeline awareness."""
        parts = []
        for stage in ("plan", "hypothesis", "coding", "draft", "review"):
            ctx = self.read_context(stage)
            if ctx:
                parts.append(f"# Context: {stage.upper()}\n{ctx}")
        return "\n\n---\n\n".join(parts)

    # ── Session log ───────────────────────────────────────────────────────────

    def log(self, role: str, text: str) -> None:
        """Append to the session log."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        with open(self._session_log, "a", encoding="utf-8") as f:
            f.write(f"\n**[{timestamp}] {role}:**\n{text}\n")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _find_files(self, pattern: str, exclude_dirs: set | None = None) -> list[str]:
        """Find files matching glob pattern, return relative paths."""
        exclude = exclude_dirs or set()
        matches = glob.glob(str(self.workspace / pattern), recursive=True)
        results = []
        for m in matches:
            rel = os.path.relpath(m, self.workspace)
            if any(ex in rel.split(os.sep) for ex in exclude):
                continue
            if os.path.isfile(m):
                results.append(rel)
        return sorted(results)[:20]
