"""
services/search/pdf_extract.py — PDF → markdown extraction for deep_analysis.

Uses pymupdf4llm.to_markdown() — converts a PDF into structured markdown with:
  - Multi-column-aware text in reading order
  - Tables as proper markdown grids (lines_strict strategy by default)
  - Headers / sections preserved
  - Optional OCR for scanned regions (hybrid: only runs on regions without
    extractable text, so it's much cheaper than docling's RapidOCR-everywhere)

We previously evaluated docling (TableFormer + RapidOCR on CUDA) but it costs
~1.5 GB VRAM per worker and we only have 8 GB shared across 8 RQ workers.
pymupdf4llm gives ~85% of docling's table accuracy at 0 VRAM and ~0.01s/page,
so every worker can run the same path without contention or warmup.

Single public API:
    extract_paper_text(pdf_path: Path | str) -> str
        Returns markdown. Never raises for normal "can't extract" cases —
        returns "" so callers can decide.
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_TABLE_SEP_RE = re.compile(r"\|[\s\-:]{3,}\|")
_PIPE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$", re.MULTILINE)
_TABLE_CAPTION_RE = re.compile(r"\bTable\s+\d+\b", re.IGNORECASE)
_FIG_CAPTION_RE = re.compile(r"\bFigure\s+\d+\b", re.IGNORECASE)
_IMG_TAG_RE = re.compile(r"!\[.*?\]\(")
_PICTURE_OMITTED_RE = re.compile(r"==> picture .*? intentionally omitted <==")


def _summarize_structure(md: str) -> dict[str, int]:
    """Count tables/figures preserved in the markdown — surfaced in logs so
    we can monitor extraction quality per-paper without sampling logs by hand."""
    return {
        "table_grids": len(_TABLE_SEP_RE.findall(md)),
        "table_rows": len(_PIPE_ROW_RE.findall(md)),
        "table_captions": len(_TABLE_CAPTION_RE.findall(md)),
        "figure_captions": len(_FIG_CAPTION_RE.findall(md)),
        "images_embedded": len(_IMG_TAG_RE.findall(md)),
        "images_omitted": len(_PICTURE_OMITTED_RE.findall(md)),
    }


def extract_paper_text(pdf_path: Path | str) -> str:
    """Extract paper text from a PDF as markdown.

    Uses pymupdf4llm for the conversion — handles tables, multi-column
    layouts, and headers correctly. Returns "" on any failure so the
    caller can emit a clean error like "No text could be extracted."
    """
    p = Path(pdf_path)
    if not p.exists():
        logger.warning("pdf_extract: file not found: %s", p)
        return ""

    try:
        import pymupdf4llm  # type: ignore
    except ImportError:
        logger.exception("pdf_extract: pymupdf4llm not installed")
        return _fallback_pymupdf_text(p)

    t0 = time.monotonic()
    try:
        # pymupdf4llm.to_markdown() returns the full document as one
        # markdown string by default. We disable image writing (no need
        # for figure PNG files on disk — captions in the markdown are
        # enough for the E3 critic) and OCR (slow + most arxiv PDFs have
        # a real text layer; the rare scanned paper falls through below).
        md = pymupdf4llm.to_markdown(
            str(p),
            write_images=False,
            embed_images=False,
            show_progress=False,
        )
        elapsed = time.monotonic() - t0
        s = _summarize_structure(md)
        logger.info(
            "pdf_extract pdf=%s chars=%d %.2fs "
            "tables=%d(rows=%d,captions=%d) figures=%d(embedded=%d,omitted=%d)",
            p.name, len(md), elapsed,
            s["table_grids"], s["table_rows"], s["table_captions"],
            s["figure_captions"], s["images_embedded"], s["images_omitted"],
        )
        if md.strip():
            return md
    except Exception:
        logger.exception("pdf_extract: pymupdf4llm failed for %s", p)

    return _fallback_pymupdf_text(p)


def _fallback_pymupdf_text(pdf_path: Path) -> str:
    """Last-resort bare-PyMuPDF text extraction. Used only when pymupdf4llm
    isn't installed or crashes on this specific PDF. Page-delimited so
    downstream callers can detect page boundaries."""
    try:
        import pymupdf  # type: ignore
    except ImportError:
        logger.exception("pdf_extract: pymupdf not installed either — cannot extract")
        return ""

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as e:
        logger.warning("pdf_extract: pymupdf could not open %s: %s", pdf_path, e)
        return ""

    try:
        parts = []
        for i, page in enumerate(doc):
            text = page.get_text("text").strip()
            if text:
                parts.append(f"--- PAGE {i + 1} ---\n{text}")
        return "\n\n".join(parts)
    finally:
        doc.close()
