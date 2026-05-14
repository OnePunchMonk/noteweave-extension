"""
search/recommender.py
======================
Generates an EXPERIMENTAL PLAN from deep-analysis results.

Two-phase approach:

    Phase 1 — RANK by trustworthiness + extract implementation metadata
    ────────────────────────────────────────────────────────────────────
    Haiku reads each paper's deep-analysis critique and ranks them by
    *least suspicious / most reproducible*.  Also extracts:
      - code_available (true/false/unknown)
      - key_hyperparams (exact values from the paper, verbatim)
      - red_flags (implementation risks / domain mismatch issues)

    Papers with trust_score < 5.0 are excluded from Phase 2.
    Papers whose analysis.txt is too short (< 100 chars) are excluded
    as low-quality (docling likely failed to extract meaningful text).

    Phase 2 — GENERATE EXPERIMENTAL PLAN
    ─────────────────────────────────────
    Haiku receives the root query (research brief) + the selected
    high-signal papers with ALL metadata and produces a Markdown document
    intended for an AI coding agent (Claude Code).

    The plan contains reasoning, decisions, and specifications — NOT code.
    Sections:
      1. Executive Summary          — problem + success criterion
      2. Critical Assessment        — why current approach is hitting its ceiling
      3. Recommended Strategy       — per-phase with method spec, hyperparams,
                                      go/no-go conditions, risk tables
      4. Dataset & Evaluation Setup — exact splits, metric definitions
      5. Hyperparameter Reference   — single table, all phases, sourced values
      6. Risk Analysis              — top risks with likelihood/impact/mitigation
      7. Timeline & Milestones      — day-by-day with success conditions
      8. Resource Requirements      — compute estimates mapped to brief hardware
      9. Implementation Spec        — file/module tree, class contracts, data
                                      schemas, integration wiring, CLI, test skeleton
     10. References                 — trust score, code availability, hyperparams

Output is saved as ``recommendations/<session_uuid>.md``.

Design:
  - Stateless: reads analyses from disk, writes Markdown to disk.
  - Swappable: provider/model from config.yaml → recommendation section.
  - DRY: reuses LLMClient for provider-agnostic calls.
  - Single Responsibility: ranking + generation are separate internal steps.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import RecommendationConfig, SearchConfig
from .download_manager import DownloadManager
from .models import PaperRecord, ResearchBrief

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Try to use the new recommender engine; fall back to legacy if unavailable
# ---------------------------------------------------------------------------
_USE_NEW_ENGINE = False
try:
    import sys as _sys
    _BL = Path(__file__).resolve().parent.parent
    if str(_BL) not in _sys.path:
        _sys.path.insert(0, str(_BL))
    from recommender.engine import RecommenderEngine as _NewEngine
    from services.llm.client import LLM as _LLM
    from services.llm.config import load_config as _load_core_config
    _USE_NEW_ENGINE = True
except ImportError:
    pass


# ---------------------------------------------------------------------------
# Data models for recommendation pipeline
# ---------------------------------------------------------------------------

@dataclass
class RankedPaper:
    """A paper with its trustworthiness ranking from Phase 1."""
    record: PaperRecord
    trust_rank: int              # 1 = most trustworthy
    trust_score: float           # 0–10 scale
    trust_rationale: str         # why it's ranked here
    analysis_text: str           # full deep-analysis critique text
    selected: bool = False       # whether selected for Phase 2
    # Phase 1 extraction fields — fed into Phase 2 plan prompt
    code_available: str = "unknown"          # "true" | "false" | "unknown"
    key_hyperparams: List[str] = field(default_factory=list)   # ["lr=3e-4", ...]
    red_flags: List[str] = field(default_factory=list)         # implementation risks


# ---------------------------------------------------------------------------
# Prompts — Phase 1: Rank by trustworthiness
# ---------------------------------------------------------------------------

# Prompts now centralized in services/agents/prompts/recommender.py.
# This module's prompts were near-duplicates of the recommender/engine.py
# versions and have been deduped to a single source of truth.
from services.agents.prompts.recommender import (
    RANK_SYSTEM_PROMPT as _RANK_SYSTEM_PROMPT,
    RANK_USER_TEMPLATE as _RANK_USER_TEMPLATE,
    PLAN_SYSTEM_PROMPT as _PLAN_SYSTEM_PROMPT,
    PLAN_USER_TEMPLATE as _PLAN_USER_TEMPLATE,
)



# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

class Recommender:
    """
    Two-phase recommendation engine:
      Phase 1: Rank papers by trustworthiness from deep-analysis.
      Phase 2: Generate action plan Markdown from high-signal papers.

    Usage:
        recommender = Recommender(cfg, download_manager)
        md_path = recommender.recommend(brief, paper_records, session_id)
    """

    def __init__(self, cfg: SearchConfig, dm: DownloadManager):
        self._cfg = cfg
        self._dm = dm
        self._rec_cfg: RecommendationConfig = cfg.recommendation

    def recommend(
        self,
        brief: ResearchBrief,
        records: List[PaperRecord],
        session_id: str,
    ) -> Optional[Path]:
        """
        Run the full recommendation pipeline.

        Tries the new RecommenderEngine first (Gemini 3.1 Pro + progress.md).
        Falls back to legacy implementation if unavailable.
        """
        if not self._rec_cfg.enabled:
            logger.info("Recommendation engine disabled in config.")
            return None

        # Filter to papers with completed analysis
        analysed = [r for r in records if r.analysis_complete]
        if not analysed:
            logger.warning("No analysed papers available for recommendation.")
            return None

        # ── Try new engine (Gemini 3.1 Pro + progress.md) ──
        if _USE_NEW_ENGINE:
            try:
                return self._recommend_new(brief, analysed, session_id)
            except Exception as e:
                logger.warning("New engine failed, falling back to legacy: %s", e)

        # ── Legacy path ──
        return self._recommend_legacy(brief, analysed, session_id)

    def _recommend_new(
        self,
        brief: ResearchBrief,
        analysed: List[PaperRecord],
        session_id: str,
    ) -> Optional[Path]:
        """Use the new RecommenderEngine with core.LLMProvider."""
        app_config = _load_core_config()
        rec_cfg = app_config.recommendation.llm
        llm = _LLM(
            model=rec_cfg.model,
            temperature=rec_cfg.temperature,
            max_tokens=rec_cfg.max_tokens,
        )
        engine = _NewEngine(llm)

        # Load analyses and build paper dicts
        papers_with_analysis = self._load_analyses(analysed)
        if not papers_with_analysis:
            return None

        paper_dicts = []
        for record, analysis_text in papers_with_analysis:
            if len(analysis_text.strip()) < 200:
                continue
            paper_dicts.append({
                "title": record.title,
                "slug": record.slug,
                "authors": record.authors,
                "year": record.year,
                "citation_count": record.citation_count,
                "abstract": record.abstract,
                "arxiv_id": record.arxiv_id,
                "url": record.url,
                "analysis_text": analysis_text,
            })

        if not paper_dicts:
            return None

        result = engine.recommend(
            brief_text=brief.to_text_block(),
            papers=paper_dicts,
            session_id=session_id,
            output_dir=self._rec_cfg.output_dir,
            generate_progress=getattr(self._rec_cfg, "generate_progress_md", True),
            suggest_hyperparams=getattr(self._rec_cfg, "suggest_hyperparam_variations", True),
        )

        if "error" in result:
            logger.error("New engine error: %s", result["error"])
            return None

        return result.get("plan_path")

    def _recommend_legacy(
        self,
        brief: ResearchBrief,
        analysed: List[PaperRecord],
        session_id: str,
    ) -> Optional[Path]:
        """Legacy recommendation path (original implementation)."""

        logger.info("=" * 60)
        logger.info("RECOMMENDATION ENGINE — %d analysed papers", len(analysed))
        logger.info("=" * 60)

        # Load analysis text for each paper
        papers_with_analysis = self._load_analyses(analysed)
        if not papers_with_analysis:
            logger.warning("Could not load any analysis text.")
            return None

        # Quality gate: drop papers whose analysis is too short to be useful
        # (indicates docling/pymupdf extraction failed to get meaningful content)
        MIN_ANALYSIS_CHARS = 200
        good_analyses = [
            (rec, txt) for rec, txt in papers_with_analysis
            if len(txt.strip()) >= MIN_ANALYSIS_CHARS
        ]
        dropped = len(papers_with_analysis) - len(good_analyses)
        if dropped:
            for rec, txt in papers_with_analysis:
                if len(txt.strip()) < MIN_ANALYSIS_CHARS:
                    logger.warning(
                        "  Dropping paper from plan (analysis too short: %d chars): %s",
                        len(txt.strip()), rec.slug,
                    )
        papers_with_analysis = good_analyses
        if not papers_with_analysis:
            logger.warning("All analyses failed quality gate (too short). Cannot generate plan.")
            return None

        # ── Phase 1: Rank by trustworthiness ──
        logger.info("[Phase 1] Ranking papers by trustworthiness...")
        ranked = self._rank_by_trust(papers_with_analysis)
        logger.info("  Trust ranking:")
        for rp in ranked:
            marker = "[Y]" if rp.selected else "[N]"
            logger.info(
                "  %s #%d [%.1f] code=%s | %s",
                marker, rp.trust_rank, rp.trust_score,
                rp.code_available,
                rp.record.title[:55],
            )

        # ── Phase 2: Generate action plan from selected papers ──
        selected = [rp for rp in ranked if rp.selected]
        if not selected:
            logger.warning("No papers passed trustworthiness threshold.")
            return None

        logger.info("[Phase 2] Generating action plan from %d papers...", len(selected))
        markdown = self._generate_plan(brief, selected)

        if not markdown:
            logger.error("Action plan generation failed.")
            return None

        # ── Save output ──
        out_dir = Path(self._rec_cfg.output_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{session_id}.md"

        # Prepend metadata header
        header = self._build_header(brief, session_id, ranked, selected)
        full_md = header + "\n\n" + markdown

        out_path.write_text(full_md, encoding="utf-8")
        logger.info("Action plan saved: %s", out_path)

        return out_path

    # ------------------------------------------------------------------
    # Phase 1: Rank by trustworthiness
    # ------------------------------------------------------------------

    def _rank_by_trust(
        self,
        papers: List[tuple[PaperRecord, str]],
    ) -> List[RankedPaper]:
        """
        Have Haiku rank papers by trustworthiness based on deep-analysis.

        Args:
            papers: list of (PaperRecord, analysis_text) tuples.

        Returns:
            List of RankedPaper, sorted by trust_score descending.
        """
        client = self._make_client()
        paper_block = self._build_rank_block(papers)

        user_msg = _RANK_USER_TEMPLATE.format(
            n=len(papers),
            paper_block=paper_block,
        )

        rankings: List[Dict[str, Any]] = []
        for attempt in range(3):
            try:
                raw = client.complete_sync(
                    system=_RANK_SYSTEM_PROMPT, user=user_msg, label="search.recommend.rank",
                )
                rankings = self._parse_rankings(raw, len(papers))
                break
            except (json.JSONDecodeError, KeyError, ValueError) as e:
                logger.warning(
                    "Ranking parse failed (attempt %d): %s", attempt + 1, e
                )
                user_msg += (
                    f"\n\nAttempt {attempt + 1} failed: {e}. "
                    "Return ONLY valid JSON."
                )

        # Build RankedPaper objects
        result: List[RankedPaper] = []
        if rankings:
            for rank_idx, entry in enumerate(rankings, 1):
                idx = entry["index"]
                if 0 <= idx < len(papers):
                    record, analysis_text = papers[idx]
                    score = entry.get("trust_score", 5.0)
                    result.append(RankedPaper(
                        record=record,
                        trust_rank=rank_idx,
                        trust_score=score,
                        trust_rationale=entry.get("rationale", ""),
                        analysis_text=analysis_text,
                        selected=score >= 5.0,
                        code_available=entry.get("code_available", "unknown"),
                        key_hyperparams=entry.get("key_hyperparams", []),
                        red_flags=entry.get("red_flags", []),
                    ))
        else:
            # Fallback: all papers selected, default scores
            logger.warning("Ranking failed, selecting all papers with default scores.")
            for i, (record, analysis_text) in enumerate(papers):
                result.append(RankedPaper(
                    record=record,
                    trust_rank=i + 1,
                    trust_score=5.0,
                    trust_rationale="Ranking failed — default score",
                    analysis_text=analysis_text,
                    selected=True,
                ))

        # Ensure sorted by trust_score descending
        result.sort(key=lambda rp: rp.trust_score, reverse=True)

        # Floor guarantee: always select at least the top 3 papers so the
        # plan is never generated from fewer than 3 sources. Papers that
        # scored below 5.0 but are in the top-3 are marked selected=True
        # but their low score is preserved and visible in the audit table.
        MIN_SELECTED = 3
        currently_selected = sum(1 for rp in result if rp.selected)
        if currently_selected < MIN_SELECTED:
            for rp in result:
                if not rp.selected:
                    rp.selected = True
                    logger.info(
                        "  Floor guarantee: including %s (score=%.1f) to reach min %d papers",
                        rp.record.title[:55], rp.trust_score, MIN_SELECTED,
                    )
                    currently_selected += 1
                    if currently_selected >= MIN_SELECTED:
                        break

        return result

    # ------------------------------------------------------------------
    # Phase 2: Generate action plan
    # ------------------------------------------------------------------

    def _generate_plan(
        self,
        brief: ResearchBrief,
        selected: List[RankedPaper],
    ) -> Optional[str]:
        """
        Generate the action plan Markdown from high-signal papers.

        Args:
            brief:    Original research brief.
            selected: Papers that passed trustworthiness filter.

        Returns:
            Markdown string, or None if generation failed.
        """
        client = self._make_client()
        papers_block = self._build_plan_block(selected)

        from datetime import datetime, timezone
        today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        user_msg = _PLAN_USER_TEMPLATE.format(
            brief_text=brief.to_text_block(),
            papers_block=papers_block,
            today_date=today_date,
        )

        total_chars = len(_PLAN_SYSTEM_PROMPT) + len(user_msg)
        logger.info(
            "[Phase 2] Single-call plan generation — context: ~%d chars (~%d tokens), "
            "papers: %d",
            total_chars, total_chars // 4, len(selected),
        )

        try:
            markdown = client.complete_sync(
                system=_PLAN_SYSTEM_PROMPT, user=user_msg, label="search.recommend.plan",
            )
            if markdown:
                return markdown
            logger.error("Plan generation returned empty response.")
        except Exception as e:
            logger.error("Plan generation failed: %s", e)

        return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_client(self):
        """Create an LLM client from recommendation config."""
        from services.llm.client import LLM
        return LLM(
            model=self._rec_cfg.model,
            temperature=self._rec_cfg.temperature,
            max_tokens=self._rec_cfg.max_tokens,
        )

    def _pick_key(self) -> str:
        """Resolve API key for the recommendation provider."""
        return {
            "openai": self._cfg.openai_key,
            "anthropic": self._cfg.anthropic_key,
            "gemini": self._cfg.gemini_key,
        }.get(self._rec_cfg.provider, "")

    def _load_analyses(
        self,
        records: List[PaperRecord],
    ) -> List[tuple[PaperRecord, str]]:
        """Load analysis text for each paper from disk (markdown or text)."""
        result = []
        for record in records:
            # Try markdown first, then text
            for ext in ("analysis.md", "analysis.txt"):
                path = self._dm.base_dir / record.slug / ext
                if path.exists():
                    text = path.read_text(encoding="utf-8")
                    result.append((record, text))
                    break
            else:
                logger.warning(
                    "No analysis file for %s, skipping from recommendation.",
                    record.slug,
                )
        return result

    @staticmethod
    def _build_rank_block(papers: List[tuple[PaperRecord, str]]) -> str:
        """Format papers for the trustworthiness ranking prompt."""
        lines = []
        for i, (record, analysis_text) in enumerate(papers):
            meta_parts = []
            if record.authors:
                meta_parts.append(f"Authors: {', '.join(record.authors[:3])}")
            if record.year:
                meta_parts.append(f"Year: {record.year}")
            if record.citation_count:
                meta_parts.append(f"Citations: {record.citation_count}")
            meta = " | ".join(meta_parts) if meta_parts else "N/A"

            abstract_preview = (
                (record.abstract[:300] + "…")
                if len(record.abstract) > 300
                else record.abstract
            )

            lines.append(
                f"[{i}] {record.title}\n"
                f"    {meta}\n"
                f"    Abstract: {abstract_preview}\n"
                f"    === DEEP ANALYSIS CRITIQUE (FULL) ===\n"
                f"    {analysis_text}\n"
            )
        return "\n".join(lines)

    @staticmethod
    def _build_plan_block(selected: List[RankedPaper]) -> str:
        """Format selected papers for the action plan prompt, including all
        implementation-relevant metadata extracted during Phase 1 ranking."""
        lines = []
        for rp in selected:
            rec = rp.record
            author_str = ", ".join(rec.authors[:3]) if rec.authors else "Unknown"
            cite_key = f"[{author_str}, {rec.year or 'n.d.'}]"

            link = ""
            if rec.arxiv_id:
                link = f"https://arxiv.org/abs/{rec.arxiv_id}"
            elif rec.url:
                link = rec.url

            # Format extracted hyperparams and red flags for the plan prompt
            hyperparam_str = (
                ", ".join(f"`{h}`" for h in rp.key_hyperparams)
                if rp.key_hyperparams else "None extracted — infer from paper text"
            )
            red_flag_str = (
                "\n".join(f"  - {f}" for f in rp.red_flags)
                if rp.red_flags else "  - None identified"
            )
            code_str = {
                "true": "YES — code is available",
                "false": "NO — must reimplement from paper",
                "unknown": "UNKNOWN — verify before starting",
            }.get(rp.code_available, "UNKNOWN")

            lines.append(
                f"### Paper #{rp.trust_rank}: {rec.title}\n"
                f"- **Citation:** {cite_key}\n"
                f"- **Link:** {link}\n"
                f"- **Trust Score:** {rp.trust_score}/10 — {rp.trust_rationale}\n"
                f"- **Code Available:** {code_str}\n"
                f"- **Extracted Hyperparameters:** {hyperparam_str}\n"
                f"- **Implementation Red Flags:**\n{red_flag_str}\n"
                f"- **Abstract:** {rec.abstract}\n"
                f"\n"
                f"- **Full Deep Analysis (use this as the authoritative source for\n"
                f"  all implementation details, algorithms, data structures,\n"
                f"  component names, and exact values — do not invent anything\n"
                f"  not present here):**\n"
                f"{rp.analysis_text}\n"
            )
        return "\n".join(lines)

    @staticmethod
    def _build_header(
        brief: ResearchBrief,
        session_id: str,
        all_ranked: List[RankedPaper],
        selected: List[RankedPaper],
    ) -> str:
        """Build the metadata header for the Markdown file."""
        lines = [
            f"---",
            f"session_id: {session_id}",
            f"generated_by: ResXiv Recommendation Engine",
            f"document_type: experimental_plan",
            f"root_query: \"{brief.system_description}\"",
            f"metric: {brief.primary_metric}",
            f"current_value: {brief.current_value}",
            f"target_value: {brief.target_value}",
            f"dataset: {brief.dataset}",
            f"hardware: {brief.hardware}",
            f"timeline_days: {brief.timeline_days}",
            f"current_method: {brief.current_method or 'unspecified'}",
            f"current_library: {brief.current_library or 'unspecified'}",
            f"papers_analysed: {len(all_ranked)}",
            f"papers_selected: {len(selected)}",
            f"trust_threshold: 5.0",
            f"---",
            f"",
            f"# Experimental Plan",
            f"> Generated by ResXiv · Session `{session_id}`",
            f"> **Intended for an AI coding agent (Claude Code).** This document contains reasoning, decisions, and specifications. The coding agent writes the implementation.",
            f"",
            f"---",
            f"",
            f"## Problem Statement",
            f"",
            f"| Field | Value |",
            f"|-------|-------|",
            f"| **System** | {brief.system_description} |",
            f"| **Metric** | {brief.primary_metric} |",
            f"| **Current** | {brief.current_value} |",
            f"| **Target** | {brief.target_value} |",
            f"| **Dataset** | {brief.dataset} |",
            f"| **Current Method** | {brief.current_method or 'unspecified'} |",
            f"| **Library** | {brief.current_library or 'unspecified'} |",
            f"| **Hardware** | {brief.hardware} |",
            f"| **Timeline** | {brief.timeline_days} days |",
            f"| **What's been tried** | {brief.tried_so_far} |",
            f"| **Prior results** | {brief.prior_results} |",
            f"| **Failure condition** | {brief.failure_condition} |",
            f"",
            f"---",
            f"",
            f"## Paper Audit Summary",
            f"",
            f"| Rank | Score | Code | Selected | Key Hyperparams | Paper |",
            f"|------|-------|------|----------|-----------------|-------|",
        ]
        for rp in all_ranked:
            sel = "[Y]" if rp.selected else "[N]"
            code = {"true": "[Y]", "false": "[N]", "unknown": "[?]"}.get(
                rp.code_available, "[?]"
            )
            hparams = (
                ", ".join(rp.key_hyperparams[:3])
                if rp.key_hyperparams else "none extracted"
            )
            lines.append(
                f"| {rp.trust_rank} | {rp.trust_score:.1f} | {code} | {sel} | "
                f"`{hparams}` | {rp.record.title[:55]} |"
            )
        lines.extend([
            f"",
            f"> **Code [Y/N/?]** = whether the paper released code.",
            f"> **Selected [Y/N]** = trust score >= 5.0, included in the spec below.",
            f"",
            f"---",
            f"",
        ])
        return "\n".join(lines)

    @staticmethod
    def _parse_rankings(
        raw: str,
        total_papers: int,
    ) -> List[Dict[str, Any]]:
        """Parse LLM ranking JSON response."""
        cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise json.JSONDecodeError("No JSON found", cleaned, 0)

        data = json.loads(match.group(0))
        rankings = data["rankings"]

        if not isinstance(rankings, list):
            raise ValueError(f"rankings must be a list, got {type(rankings)}")

        # Validate
        seen_indices: set[int] = set()
        validated: List[Dict[str, Any]] = []
        for entry in rankings:
            idx = int(entry["index"])
            if 0 <= idx < total_papers and idx not in seen_indices:
                seen_indices.add(idx)
                # Normalise code_available to string
                code_raw = entry.get("code_available", "unknown")
                if isinstance(code_raw, bool):
                    code_raw = "true" if code_raw else "false"
                validated.append({
                    "index": idx,
                    "trust_score": float(entry.get("trust_score", 5.0)),
                    "rationale": str(entry.get("rationale", "")),
                    "code_available": str(code_raw).lower(),
                    "key_hyperparams": list(entry.get("key_hyperparams", [])),
                    "red_flags": list(entry.get("red_flags", [])),
                })

        if not validated:
            raise ValueError("No valid rankings parsed")

        # Sort by trust_score descending
        validated.sort(key=lambda x: x["trust_score"], reverse=True)
        return validated
