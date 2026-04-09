"""
search/download_manager.py
===========================
Manages the ``downloads/`` folder — a persistent, cache-aware store of
papers and their analysis results.

Folder layout::

    downloads/
    ├── listt5_listwise_reranking_with_fusion_in_decoder/
    │   ├── metadata.json      ← PaperRecord serialised
    │   ├── paper.pdf           ← downloaded from arXiv
    │   └── analysis.txt        ← deep_analysis critique output
    ├── bm25_query_augmentation_learned_end_to_end/
    │   ├── metadata.json
    │   ├── paper.pdf
    │   └── analysis.txt
    └── ...

Cache semantics:
  - If ``downloads/<slug>/metadata.json`` exists → paper is "known".
  - If ``paper.pdf`` exists → PDF already downloaded.
  - If ``analysis.txt`` exists → deep analysis already done.
  - ``skip_if_cached`` in config controls whether to re-run analysis.

Design:
  - Stateless: no in-memory DB; the filesystem IS the cache.
  - Deterministic slugs: ``PaperRecord.slug_from_title(title)``
  - Safe for concurrent runs: each paper has its own directory.
  - Swappable PDF source: arXiv by default, S2 pdf_url fallback.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Optional

import requests

from .config import DownloadsConfig, SearchConfig
from .models import Paper, PaperRecord

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

class DownloadManager:
    """
    Manages paper downloads and metadata persistence.

    Instantiate with a config, then call ``ensure_paper()`` for each paper.
    The manager handles caching, download, and metadata storage.
    """

    def __init__(self, cfg: SearchConfig):
        self._cfg = cfg
        self._base = Path(cfg.downloads.base_dir).resolve()
        self._base.mkdir(parents=True, exist_ok=True)
        logger.info("Download cache: %s", self._base)

    @property
    def base_dir(self) -> Path:
        return self._base

    # ------------------------------------------------------------------
    # Cache lookup
    # ------------------------------------------------------------------

    def is_cached(self, slug: str) -> bool:
        """Check if a paper folder + metadata.json already exist."""
        return (self._base / slug / "metadata.json").exists()

    def is_pdf_downloaded(self, slug: str) -> bool:
        """Check if the PDF is already downloaded."""
        return (self._base / slug / "paper.pdf").exists()

    def is_analysis_done(self, slug: str) -> bool:
        """Check if deep analysis has been completed."""
        return (self._base / slug / "analysis.txt").exists()

    def load_record(self, slug: str) -> Optional[PaperRecord]:
        """Load PaperRecord from disk if cached."""
        meta_path = self._base / slug / "metadata.json"
        if not meta_path.exists():
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return _dict_to_record(data)
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning("Failed to load metadata for %s: %s", slug, e)
            return None

    # ------------------------------------------------------------------
    # Core: ensure paper is downloaded + tracked
    # ------------------------------------------------------------------

    def ensure_paper(
        self,
        paper: Paper,
        session_id: str = "",
    ) -> PaperRecord:
        """
        Ensure a paper is tracked, downloaded, and metadata is persisted.

        If the paper folder already exists (cache hit), loads existing record
        and appends the new session_id. If not, creates everything fresh.

        Args:
            paper:      Paper model from search pipeline.
            session_id: UUID of the current query session.

        Returns:
            PaperRecord with pdf_downloaded reflecting current state.
        """
        slug = PaperRecord.slug_from_title(paper.title)
        paper_dir = self._base / slug
        paper_dir.mkdir(parents=True, exist_ok=True)

        # Try loading existing record
        existing = self.load_record(slug)
        if existing is not None:
            logger.info("Cache hit: %s", slug)
            if session_id and session_id not in existing.session_ids:
                existing.session_ids.append(session_id)
            # Reconcile flags against actual disk state (stale JSON can lie)
            existing.pdf_downloaded = self.is_pdf_downloaded(slug)
            existing.analysis_complete = self.is_analysis_done(slug)
            if existing.pdf_downloaded and not existing.pdf_path:
                existing.pdf_path = "paper.pdf"
            if existing.analysis_complete and not existing.analysis_path:
                existing.analysis_path = "analysis.txt"
            # Update scores from current rerank (may differ per session)
            existing.rerank_score = paper.rerank_score
            existing.rerank_rationale = paper.rerank_rationale
            self._save_record(existing)
            return existing

        # New paper — create record
        record = PaperRecord.from_paper(paper, session_id=session_id)
        logger.info("New paper: %s", slug)

        # Download PDF
        if self._cfg.downloads.download_pdf:
            pdf_path = paper_dir / "paper.pdf"
            if not pdf_path.exists():
                success = self._download_pdf(paper, pdf_path)
                record.pdf_downloaded = success
                record.pdf_path = "paper.pdf" if success else None
            else:
                record.pdf_downloaded = True
                record.pdf_path = "paper.pdf"

        self._save_record(record)
        return record

    # ------------------------------------------------------------------
    # PDF download
    # ------------------------------------------------------------------

    def _download_pdf(self, paper: Paper, dest: Path) -> bool:
        """
        Download PDF for a paper.

        Priority:
          1. paper.pdf_url (if set and reachable)
          2. arXiv PDF URL constructed from arxiv_id
          3. arXiv title search fallback (for journal papers without arxiv_id)
          4. S2 URL fallback

        Returns True if download succeeded.
        """
        urls_to_try = []

        # Priority 1: explicit pdf_url
        if paper.pdf_url:
            urls_to_try.append(paper.pdf_url)

        # Priority 2: arXiv
        if paper.arxiv_id:
            arxiv_url = f"https://arxiv.org/pdf/{paper.arxiv_id}.pdf"
            if arxiv_url not in urls_to_try:
                urls_to_try.append(arxiv_url)

        # Priority 3: paper URL (might be a direct link)
        if paper.url and paper.url not in urls_to_try:
            urls_to_try.append(paper.url)

        for url in urls_to_try:
            try:
                logger.info("  Downloading PDF: %s", url[:100])
                resp = requests.get(
                    url,
                    timeout=self._cfg.downloads.pdf_timeout_sec,
                    headers={"User-Agent": "ResXiv-Bot/1.0"},
                    allow_redirects=True,
                )
                if resp.status_code == 200 and _looks_like_pdf(resp.content):
                    size_mb = len(resp.content) / (1024 * 1024)
                    max_mb = self._cfg.downloads.pdf_max_size_mb
                    if size_mb > max_mb:
                        logger.warning(
                            "  PDF too large (%.1f MB > %.1f MB cap), skipping: %s",
                            size_mb, max_mb, url[:80],
                        )
                        # Try next URL — another mirror may be smaller
                        continue
                    dest.write_bytes(resp.content)
                    logger.info("  PDF saved: %s (%.1f MB)", dest.name, size_mb)
                    return True
                else:
                    logger.warning(
                        "  PDF download failed (status=%d, pdf=%s): %s",
                        resp.status_code, _looks_like_pdf(resp.content), url[:80],
                    )
            except requests.RequestException as e:
                logger.warning("  PDF download error: %s (%s)", url[:80], e)

            time.sleep(1)

        # Priority 4: arXiv title search fallback (catches journal papers that
        # have an arXiv preprint under a slightly different URL)
        if not paper.arxiv_id:
            arxiv_id = self._arxiv_title_search(paper.title)
            if arxiv_id:
                fallback_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
                logger.info("  arXiv title-search fallback: %s", arxiv_id)
                try:
                    resp = requests.get(
                        fallback_url,
                        timeout=self._cfg.downloads.pdf_timeout_sec,
                        headers={"User-Agent": "ResXiv-Bot/1.0"},
                        allow_redirects=True,
                    )
                    if resp.status_code == 200 and _looks_like_pdf(resp.content):
                        dest.write_bytes(resp.content)
                        logger.info(
                            "  PDF saved via arXiv fallback: %s (%d bytes)",
                            dest.name, len(resp.content),
                        )
                        return True
                except requests.RequestException as e:
                    logger.warning("  arXiv fallback error: %s", e)

        logger.warning("  All PDF download attempts failed for: %s", paper.title[:60])
        return False

    @staticmethod
    def _arxiv_title_search(title: str) -> Optional[str]:
        """Search arXiv by title and return the first matching arxiv_id."""
        try:
            import urllib.parse
            query = urllib.parse.quote(f'ti:"{title}"')
            url = f"https://export.arxiv.org/api/query?search_query={query}&max_results=1"
            resp = requests.get(url, timeout=10, headers={"User-Agent": "ResXiv-Bot/1.0"})
            if resp.status_code != 200:
                return None
            # Parse the Atom XML minimally
            import re
            match = re.search(
                r"<id>https?://arxiv\.org/abs/([^<]+)</id>",
                resp.text,
            )
            if match:
                return match.group(1).strip()
        except Exception as e:
            logger.debug("arXiv title search error: %s", e)
        return None

    # ------------------------------------------------------------------
    # Record persistence
    # ------------------------------------------------------------------

    def _save_record(self, record: PaperRecord) -> None:
        """Persist PaperRecord to metadata.json."""
        paper_dir = self._base / record.slug
        paper_dir.mkdir(parents=True, exist_ok=True)
        meta_path = paper_dir / "metadata.json"

        data = asdict(record)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def save_analysis(self, slug: str, analysis_text: str) -> None:
        """Write analysis.txt into the paper's folder."""
        paper_dir = self._base / slug
        paper_dir.mkdir(parents=True, exist_ok=True)
        out_path = paper_dir / "analysis.txt"
        out_path.write_text(analysis_text, encoding="utf-8")
        logger.info("  Analysis saved: %s", out_path)

        # Update record
        record = self.load_record(slug)
        if record:
            record.analysis_complete = True
            record.analysis_path = "analysis.txt"
            self._save_record(record)

    def save_analysis_json(self, slug: str, analysis_result: dict) -> None:
        """Write full analysis JSON into the paper's folder."""
        paper_dir = self._base / slug
        paper_dir.mkdir(parents=True, exist_ok=True)
        out_path = paper_dir / "analysis.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(analysis_result, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Listing / search
    # ------------------------------------------------------------------

    def list_all_slugs(self) -> list[str]:
        """List all paper slugs in the downloads folder."""
        return [
            d.name
            for d in self._base.iterdir()
            if d.is_dir() and (d / "metadata.json").exists()
        ]

    def find_by_title(self, title: str) -> Optional[PaperRecord]:
        """Look up a paper by title (generates slug and checks cache)."""
        slug = PaperRecord.slug_from_title(title)
        return self.load_record(slug)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _looks_like_pdf(content: bytes) -> bool:
    """Check if the first bytes look like a PDF."""
    return content[:5] == b"%PDF-"


def _dict_to_record(data: dict) -> PaperRecord:
    """Reconstruct a PaperRecord from a JSON dict."""
    return PaperRecord(
        title=data.get("title", ""),
        slug=data.get("slug", ""),
        arxiv_id=data.get("arxiv_id"),
        doi=data.get("doi"),
        url=data.get("url"),
        pdf_url=data.get("pdf_url"),
        authors=data.get("authors", []),
        year=data.get("year"),
        venue=data.get("venue", ""),
        citation_count=data.get("citation_count", 0),
        abstract=data.get("abstract", ""),
        rerank_score=data.get("rerank_score"),
        rerank_rationale=data.get("rerank_rationale", ""),
        pdf_path=data.get("pdf_path"),
        pdf_downloaded=data.get("pdf_downloaded", False),
        analysis_complete=data.get("analysis_complete", False),
        analysis_path=data.get("analysis_path"),
        analysis_summary=data.get("analysis_summary", {}),
        session_ids=data.get("session_ids", []),
    )
