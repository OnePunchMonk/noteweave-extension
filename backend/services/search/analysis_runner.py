"""
search/analysis_runner.py
==========================
Runs deep analysis on downloaded papers and stores results in the
paper's download folder.

Pipeline per paper:
  1. Check cache: if ``analysis.md`` (or legacy ``analysis.txt``) exists, load and return it.
  2. Check PDF: if ``paper.pdf`` exists, convert via pymupdf/docling.
  3. Run ``deep_analysis.analyze_paper()`` on the extracted JSON.
  4. Save ``analysis.md`` (human-readable markdown critique) and
     ``analysis.json`` (full structured result) in the paper folder.

Design:
  - Stateless: all state lives on disk in the downloads/ tree.
  - Swappable: the analysis engine is imported from ``deep_analysis``.
  - Cache-respecting: never re-analyses a paper if results exist.
  - Markdown-first: outputs .md by default (configurable).
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .config import AnalysisConfig, SearchConfig
from .download_manager import DownloadManager
from .models import PaperRecord

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Ensure deep_analysis and benchmark1 are importable
# ---------------------------------------------------------------------------
_BASELINE = Path(__file__).resolve().parent.parent  # .../Baseline testing/
if str(_BASELINE) not in sys.path:
    sys.path.insert(0, str(_BASELINE))


# ---------------------------------------------------------------------------
# Protocol for analysis engine (enables swapping)
# ---------------------------------------------------------------------------

class AnalysisEngine:
    """
    Wrapper around deep_analysis that handles:
      - PDF → text extraction via docling
      - Running the 2-pass taxonomy critique
      - Returning structured results
    """

    def __init__(self, config_path: str | None = None, domain: str = "auto"):
        self._config_path = config_path
        self._domain = domain

    def analyze_pdf(self, pdf_path: Path, title: str = "unknown") -> Dict[str, Any]:
        """
        Analyse a paper PDF end-to-end:
          1. Extract text via docling
          2. Run deep_analysis.analyze_paper()

        Args:
            pdf_path: Path to the paper PDF.
            title:    Paper title for logging.

        Returns:
            Full analysis result dict from deep_analysis.
        """
        logger.info("  Extracting text from: %s", pdf_path.name)
        paper_json = self._pdf_to_json(pdf_path, title)

        logger.info("  Running deep analysis on: %s", title[:60])
        from deep_analysis import analyze_paper, load_config

        config = load_config(self._config_path)
        result = analyze_paper(
            paper_json=paper_json,
            config=config,
            domain=self._domain,
        )
        return result

    # Minimum chars-per-page to consider pymupdf extraction successful.
    # Below this threshold the PDF is likely scanned/image-only, so we
    # fall back to docling (which runs an OCR pipeline).
    _MIN_CHARS_PER_PAGE = 80

    @staticmethod
    def _pdf_to_json(pdf_path: Path, title: str) -> Dict[str, Any]:
        """
        Convert a PDF to the {section: text} JSON format expected by
        deep_analysis.analyze_paper().

        Strategy (fast-first):
          1. pymupdf  — milliseconds, works for all digitally-typeset PDFs.
          2. docling   — minutes on CPU, used ONLY when pymupdf yields fewer
                         than _MIN_CHARS_PER_PAGE chars/page (scanned PDFs).
        """
        text = ""
        used_fallback = False

        # ── Primary: pymupdf (fast, CPU-friendly) ──
        try:
            import pymupdf
            doc = pymupdf.open(str(pdf_path))
            pages = len(doc)
            parts = [
                f"--- PAGE {i+1} ---\n{page.get_text('text').strip()}"
                for i, page in enumerate(doc)
            ]
            text = "\n\n".join(parts)
            chars_per_page = len(text) / max(pages, 1)
            logger.info(
                "  pymupdf: %d chars over %d pages (%.0f chars/page)",
                len(text), pages, chars_per_page,
            )

            # If yield is very low the PDF is probably scanned — fall through
            if chars_per_page < AnalysisEngine._MIN_CHARS_PER_PAGE:
                logger.warning(
                    "  pymupdf yield too low (%.0f chars/page) — "
                    "likely scanned PDF, trying docling OCR",
                    chars_per_page,
                )
                used_fallback = True
                text = ""
        except Exception as e:
            logger.warning("  pymupdf failed (%s), trying docling", e)
            used_fallback = True

        # ── Fallback: docling (handles scanned/image PDFs, runs on GPU if available) ──
        if used_fallback or not text:
            try:
                from docling.document_converter import DocumentConverter, PdfFormatOption
                from docling.datamodel.pipeline_options import (
                    PdfPipelineOptions,
                    AcceleratorOptions,
                    AcceleratorDevice,
                )
                # Use CUDA if available, fall back to AUTO (lets docling decide)
                try:
                    import torch
                    device = AcceleratorDevice.CUDA if torch.cuda.is_available() else AcceleratorDevice.AUTO
                except ImportError:
                    device = AcceleratorDevice.AUTO

                pipeline_opts = PdfPipelineOptions()
                pipeline_opts.accelerator_options = AcceleratorOptions(
                    device=device,
                    num_threads=8,
                )
                logger.info("  docling: using accelerator device=%s", device.value)

                converter = DocumentConverter(
                    format_options={
                        "pdf": PdfFormatOption(pipeline_options=pipeline_opts),
                    }
                )
                result = converter.convert(str(pdf_path))
                text = result.document.export_to_markdown()
                logger.info("  docling: %d chars", len(text))
            except Exception as e2:
                logger.error("  Both pymupdf and docling failed: %s", e2)
                raise RuntimeError(
                    f"Cannot extract text from {pdf_path}: {e2}"
                ) from e2

        if not text.strip():
            raise RuntimeError(f"No text extracted from {pdf_path}")

        # Build the paper JSON structure expected by deep_analysis
        return {
            "_meta": {"title": title, "source": str(pdf_path)},
            "full_text": text,
        }

    @staticmethod
    def extract_critique_text(result: Dict[str, Any]) -> str:
        """
        Extract the human-readable critique text from a deep_analysis result.

        Falls back gracefully if structure is unexpected.
        """
        # Try the primary critique text
        critiques = result.get("critique", {}).get("critiques", {})
        for provider, data in critiques.items():
            if isinstance(data, dict) and data.get("text"):
                return data["text"]

        # Fallback to synthesis executive_summary
        synthesis = result.get("synthesis", {})
        if synthesis.get("executive_summary"):
            return synthesis["executive_summary"]

        return json.dumps(result, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

class AnalysisRunner:
    """
    Orchestrates deep analysis for papers in the download cache.

    Usage:
        runner = AnalysisRunner(cfg, download_manager)
        runner.analyze_paper(record)
    """

    def __init__(
        self,
        cfg: SearchConfig,
        dm: DownloadManager,
        engine: Optional[AnalysisEngine] = None,
    ):
        self._cfg = cfg
        self._dm = dm
        self._engine = engine or AnalysisEngine(
            config_path=cfg.analysis.config_path,
            domain=cfg.analysis.domain,
        )

    def analyze_paper(self, record: PaperRecord) -> Optional[Dict[str, Any]]:
        """
        Run deep analysis on a paper. Respects cache.

        Args:
            record: PaperRecord with pdf_downloaded=True.

        Returns:
            Full analysis result dict, or None if analysis cannot run.
        """
        if not self._cfg.analysis.enabled:
            logger.info("  Analysis disabled in config, skipping: %s", record.slug)
            return None

        # Check cache
        if self._dm.is_analysis_done(record.slug) and self._cfg.downloads.skip_if_cached:
            logger.info("  Analysis cached, loading: %s", record.slug)
            return self._load_cached_analysis(record.slug)

        # Check PDF
        if not record.pdf_downloaded:
            logger.warning("  No PDF available, cannot analyse: %s", record.slug)
            return None

        pdf_path = self._dm.base_dir / record.slug / "paper.pdf"
        if not pdf_path.exists():
            logger.warning("  PDF file missing: %s", pdf_path)
            return None

        try:
            result = self._engine.analyze_pdf(pdf_path, title=record.title)

            # Save analysis.md (human-readable markdown critique)
            critique_text = AnalysisEngine.extract_critique_text(result)

            # Save as markdown (primary) + legacy txt for backward compat
            md_path = self._dm.base_dir / record.slug / "analysis.md"
            md_path.write_text(
                f"# Analysis: {record.title}\n\n{critique_text}",
                encoding="utf-8",
            )
            # Also save legacy .txt for any code still looking for it
            self._dm.save_analysis(record.slug, critique_text)

            # Save analysis.json (full structured)
            self._dm.save_analysis_json(record.slug, result)

            # Update record
            record.analysis_complete = True
            record.analysis_path = "analysis.md"

            # Extract summary for the record
            synthesis = result.get("synthesis", {})
            record.analysis_summary = {
                "signal_quality": synthesis.get("signal_quality", ""),
                "recommendation": synthesis.get("recommendation", ""),
                "top_limitation": synthesis.get("top_hidden_limitation", ""),
            }

            return result

        except Exception as e:
            logger.error("  Deep analysis failed for %s: %s", record.slug, e, exc_info=True)
            return None

    def _load_cached_analysis(self, slug: str) -> Optional[Dict[str, Any]]:
        """Load cached analysis.json from disk."""
        json_path = self._dm.base_dir / slug / "analysis.json"
        if json_path.exists():
            with open(json_path, "r", encoding="utf-8") as f:
                return json.load(f)

        # Fallback: only analysis.md or analysis.txt exists (from older run)
        for ext in ("analysis.md", "analysis.txt"):
            txt_path = self._dm.base_dir / slug / ext
            if txt_path.exists():
                text = txt_path.read_text(encoding="utf-8")
                return {"synthesis": {"executive_summary": text}}

        return None
