"""
recommender/engine.py
======================
Recommendation engine.

Two-phase approach:
    Phase 1: Rank papers by trustworthiness (0-10 scale)
    Phase 2: Generate experimental plan markdown

Uses:
    - core.LLMProvider (unified LLM client)
    - Gemini 3.1 Pro as default model
    - progress.md generation
    - Hyperparameter variation suggestions
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class RankedPaper:
    """A paper with its trustworthiness ranking from Phase 1."""
    title: str
    slug: str
    trust_rank: int              # 1 = most trustworthy
    trust_score: float           # 0–10 scale
    trust_rationale: str
    analysis_text: str           # full deep-analysis critique text
    selected: bool = False
    # Extraction fields
    code_available: str = "unknown"
    key_hyperparams: List[str] = field(default_factory=list)
    red_flags: List[str] = field(default_factory=list)
    # Paper metadata
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    citation_count: int = 0
    abstract: str = ""
    arxiv_id: Optional[str] = None
    url: Optional[str] = None


from services.agents.prompts.recommender import (
    RANK_SYSTEM_PROMPT as _RANK_SYSTEM_PROMPT,
    RANK_USER_TEMPLATE as _RANK_USER_TEMPLATE,
    PLAN_SYSTEM_PROMPT as _PLAN_SYSTEM_PROMPT,
    PLAN_USER_TEMPLATE as _PLAN_USER_TEMPLATE,
)



class RecommenderEngine:
    """
    Refactored recommendation engine.

    Uses services.llm.client.LLM for all LLM calls.
    Generates progress.md alongside the experimental plan.

    Usage:
        from services.llm.client import LLM
        from recommender import RecommenderEngine

        llm = LLM("gpt-5.4")
        engine = RecommenderEngine(llm)
        result = engine.recommend(brief_text, papers, session_id)
    """

    # Trust score threshold for Phase 2 inclusion
    TRUST_THRESHOLD = 5.0
    # Minimum papers guaranteed for plan generation
    MIN_SELECTED = 3
    # Minimum analysis chars to consider valid
    MIN_ANALYSIS_CHARS = 200

    def __init__(self, llm_provider):
        """
        Args:
            llm_provider: A core.LLMProvider instance.
        """
        self._llm = llm_provider

    def recommend(
        self,
        brief_text: str,
        papers: List[Dict[str, Any]],
        session_id: str,
        output_dir: str | Path = "recommendations",
        generate_progress: bool = True,
        suggest_hyperparams: bool = True,
    ) -> Dict[str, Any]:
        """
        Run the full recommendation pipeline.

        Args:
            brief_text: The research brief as a text block.
            papers: List of dicts with keys: title, slug, authors, year,
                    citation_count, abstract, arxiv_id, url, analysis_text.
            session_id: UUID for this session.
            output_dir: Where to save output files.
            generate_progress: Whether to generate progress.md.
            suggest_hyperparams: Whether to suggest hyperparameter variations.

        Returns:
            Dict with keys: plan_path, progress_path, trust_ranking,
            ranked_papers, plan_markdown.
        """
        out_dir = Path(output_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        # Quality gate — drop papers with too-short analysis
        valid_papers = [
            p for p in papers
            if len(p.get("analysis_text", "").strip()) >= self.MIN_ANALYSIS_CHARS
        ]
        if not valid_papers:
            logger.warning("No papers passed analysis quality gate.")
            return {"error": "No valid papers for recommendation"}

        # ── Phase 1: Rank by trustworthiness ──
        logger.info("[Phase 1] Ranking %d papers by trustworthiness...", len(valid_papers))
        ranked = self._rank_by_trust(valid_papers)

        # ── Phase 2: Generate plan from selected papers ──
        selected = [rp for rp in ranked if rp.selected]
        if not selected:
            logger.warning("No papers passed trust threshold.")
            return {"error": "No papers passed trust threshold", "ranked_papers": ranked}

        logger.info("[Phase 2] Generating plan from %d papers...", len(selected))
        plan_md = self._generate_plan(brief_text, selected)

        if not plan_md:
            return {"error": "Plan generation failed", "ranked_papers": ranked}

        # Build header + save plan (progress tracking is now part of the plan)
        header = self._build_header(brief_text, session_id, ranked, selected)
        full_plan = header + "\n\n" + plan_md
        plan_path = out_dir / f"{session_id}.md"
        plan_path.write_text(full_plan, encoding="utf-8")
        logger.info("Plan saved (includes progress tracking): %s", plan_path)

        return {
            "plan_path": plan_path,
            "progress_path": None,  # merged into plan
            "plan_markdown": full_plan,
            "ranked_papers": ranked,
            "trust_ranking": [
                {
                    "title": rp.title,
                    "trust_score": rp.trust_score,
                    "selected": rp.selected,
                    "code_available": rp.code_available,
                    "key_hyperparams": rp.key_hyperparams,
                }
                for rp in ranked
            ],
        }

    # ------------------------------------------------------------------
    # Phase 1: Rank by trustworthiness
    # ------------------------------------------------------------------

    def _rank_by_trust(
        self,
        papers: List[Dict[str, Any]],
    ) -> List[RankedPaper]:
        """Rank papers by trustworthiness using LLM."""
        paper_block = self._build_rank_block(papers)
        user_msg = _RANK_USER_TEMPLATE.format(
            n=len(papers),
            paper_block=paper_block,
        )

        rankings: List[Dict[str, Any]] = []
        for attempt in range(3):
            try:
                raw = self._llm.complete_sync(
                    system=_RANK_SYSTEM_PROMPT,
                    user=user_msg,
                    label="recommend.phase1_rank",
                )
                rankings = self._parse_rankings(raw, len(papers))
                break
            except (json.JSONDecodeError, KeyError, ValueError) as e:
                logger.warning("Ranking parse failed (attempt %d): %s", attempt + 1, e)
                user_msg += f"\n\nAttempt {attempt + 1} failed: {e}. Return ONLY valid JSON."

        # Build RankedPaper objects
        result: List[RankedPaper] = []
        if rankings:
            for rank_idx, entry in enumerate(rankings, 1):
                idx = entry["index"]
                if 0 <= idx < len(papers):
                    p = papers[idx]
                    result.append(RankedPaper(
                        title=p.get("title", ""),
                        slug=p.get("slug", ""),
                        trust_rank=rank_idx,
                        trust_score=entry.get("trust_score", 5.0),
                        trust_rationale=entry.get("rationale", ""),
                        analysis_text=p.get("analysis_text", ""),
                        selected=entry.get("trust_score", 5.0) >= self.TRUST_THRESHOLD,
                        code_available=entry.get("code_available", "unknown"),
                        key_hyperparams=entry.get("key_hyperparams", []),
                        red_flags=entry.get("red_flags", []),
                        authors=p.get("authors", []),
                        year=p.get("year"),
                        citation_count=p.get("citation_count", 0),
                        abstract=p.get("abstract", ""),
                        arxiv_id=p.get("arxiv_id"),
                        url=p.get("url"),
                    ))
        else:
            logger.warning("Ranking failed, selecting all with default scores.")
            for i, p in enumerate(papers):
                result.append(RankedPaper(
                    title=p.get("title", ""),
                    slug=p.get("slug", ""),
                    trust_rank=i + 1,
                    trust_score=5.0,
                    trust_rationale="Ranking failed — default",
                    analysis_text=p.get("analysis_text", ""),
                    selected=True,
                    authors=p.get("authors", []),
                    year=p.get("year"),
                    citation_count=p.get("citation_count", 0),
                    abstract=p.get("abstract", ""),
                    arxiv_id=p.get("arxiv_id"),
                    url=p.get("url"),
                ))

        result.sort(key=lambda rp: rp.trust_score, reverse=True)

        # Floor guarantee
        currently_selected = sum(1 for rp in result if rp.selected)
        if currently_selected < self.MIN_SELECTED:
            for rp in result:
                if not rp.selected:
                    rp.selected = True
                    currently_selected += 1
                    if currently_selected >= self.MIN_SELECTED:
                        break

        return result

    # ------------------------------------------------------------------
    # Phase 2: Generate plan
    # ------------------------------------------------------------------

    def _generate_plan(
        self,
        brief_text: str,
        selected: List[RankedPaper],
    ) -> Optional[str]:
        """Generate the experimental plan markdown."""
        papers_block = self._build_plan_block(selected)
        today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        user_msg = _PLAN_USER_TEMPLATE.format(
            brief_text=brief_text,
            papers_block=papers_block,
            today_date=today_date,
        )

        try:
            return self._llm.complete_with_continuation_sync(
                system=_PLAN_SYSTEM_PROMPT,
                user=user_msg,
                label="recommend.phase2_plan",
            )
        except Exception as e:
            logger.error("Plan generation failed: %s", e)
            return None

    # ------------------------------------------------------------------
    # Formatting helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_rank_block(papers: List[Dict[str, Any]]) -> str:
        lines = []
        for i, p in enumerate(papers):
            meta_parts = []
            authors = p.get("authors", [])
            if authors:
                meta_parts.append(f"Authors: {', '.join(authors[:3])}")
            if p.get("year"):
                meta_parts.append(f"Year: {p['year']}")
            if p.get("citation_count"):
                meta_parts.append(f"Citations: {p['citation_count']}")
            meta = " | ".join(meta_parts) if meta_parts else "N/A"

            abstract = p.get("abstract", "")
            abstract_preview = (abstract[:300] + "…") if len(abstract) > 300 else abstract

            lines.append(
                f"[{i}] {p.get('title', 'Unknown')}\n"
                f"    {meta}\n"
                f"    Abstract: {abstract_preview}\n"
                f"    === DEEP ANALYSIS CRITIQUE (FULL) ===\n"
                f"    {p.get('analysis_text', '')}\n"
            )
        return "\n".join(lines)

    @staticmethod
    def _build_plan_block(selected: List[RankedPaper]) -> str:
        lines = []
        for rp in selected:
            author_str = ", ".join(rp.authors[:3]) if rp.authors else "Unknown"
            cite_key = f"[{author_str}, {rp.year or 'n.d.'}]"

            link = ""
            if rp.arxiv_id:
                link = f"https://arxiv.org/abs/{rp.arxiv_id}"
            elif rp.url:
                link = rp.url

            hyperparam_str = (
                ", ".join(f"`{h}`" for h in rp.key_hyperparams)
                if rp.key_hyperparams else "None extracted"
            )
            red_flag_str = (
                "\n".join(f"  - {f}" for f in rp.red_flags)
                if rp.red_flags else "  - None identified"
            )

            lines.append(
                f"### Paper #{rp.trust_rank}: {rp.title}\n"
                f"- **Citation:** {cite_key}\n"
                f"- **Link:** {link}\n"
                f"- **Trust Score:** {rp.trust_score}/10 — {rp.trust_rationale}\n"
                f"- **Code Available:** {rp.code_available}\n"
                f"- **Hyperparameters:** {hyperparam_str}\n"
                f"- **Red Flags:**\n{red_flag_str}\n"
                f"- **Abstract:** {rp.abstract}\n"
                f"\n"
                f"- **Full Deep Analysis:**\n{rp.analysis_text}\n"
            )
        return "\n".join(lines)

    @staticmethod
    def _build_papers_summary(ranked: List[RankedPaper]) -> str:
        lines = ["| Rank | Score | Code | Selected | Paper |",
                 "|------|-------|------|----------|-------|"]
        for rp in ranked:
            sel = "✓" if rp.selected else "✗"
            code = {"true": "✓", "false": "✗", "unknown": "?"}.get(
                rp.code_available, "?")
            lines.append(
                f"| {rp.trust_rank} | {rp.trust_score:.1f} | {code} | "
                f"{sel} | {rp.title[:55]} |"
            )
        return "\n".join(lines)

    @staticmethod
    def _build_header(
        brief_text: str,
        session_id: str,
        ranked: List[RankedPaper],
        selected: List[RankedPaper],
    ) -> str:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            "---",
            f"session_id: {session_id}",
            f"generated_at: {now}",
            "generated_by: ResXiv Recommendation Engine",
            "document_type: experimental_plan",
            f"papers_analysed: {len(ranked)}",
            f"papers_selected: {len(selected)}",
            f"trust_threshold: {RecommenderEngine.TRUST_THRESHOLD}",
            "---",
            "",
            "# Experimental Plan",
            f"> Generated by ResXiv · Session `{session_id}`",
            "",
            "---",
            "",
            "## Paper Audit Summary",
            "",
            "| Rank | Score | Code | Selected | Hyperparams | Paper |",
            "|------|-------|------|----------|-------------|-------|",
        ]
        for rp in ranked:
            sel = "[Y]" if rp.selected else "[N]"
            code = {"true": "[Y]", "false": "[N]", "unknown": "[?]"}.get(
                rp.code_available, "[?]")
            hparams = ", ".join(rp.key_hyperparams[:3]) if rp.key_hyperparams else "none"
            lines.append(
                f"| {rp.trust_rank} | {rp.trust_score:.1f} | {code} | {sel} | "
                f"`{hparams}` | {rp.title[:55]} |"
            )
        lines.extend(["", "---", ""])
        return "\n".join(lines)

    @staticmethod
    def _parse_rankings(raw: str, total_papers: int) -> List[Dict[str, Any]]:
        """Parse LLM ranking JSON response."""
        cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise json.JSONDecodeError("No JSON found", cleaned, 0)

        data = json.loads(match.group(0))
        rankings = data["rankings"]

        if not isinstance(rankings, list):
            raise ValueError(f"rankings must be a list, got {type(rankings)}")

        seen_indices: set = set()
        validated: List[Dict[str, Any]] = []
        for entry in rankings:
            idx = int(entry["index"])
            if 0 <= idx < total_papers and idx not in seen_indices:
                seen_indices.add(idx)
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

        validated.sort(key=lambda x: x["trust_score"], reverse=True)
        return validated
