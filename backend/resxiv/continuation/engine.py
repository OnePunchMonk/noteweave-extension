"""
continuation/engine.py
=======================
Agentic continuation engine.

The user provides a path to a progress.md file. The engine:
  1. Loads the progress.md and extracts current state
  2. Loads the papers used and previous recommender content
  3. With the persona of a senior research engineer, generates
     a continuation markdown that:
     - Summarizes what has been done
     - Decides the next step (re-search, re-analyze, tune, or advance)
     - Generates specific instructions for the next phase
  4. The LLM decides the next outcome and where to start from

Design:
  - Stateless: reads progress from disk, writes continuation to disk
  - Swappable: uses core.LLMProvider
  - Agentic: LLM decides what to do next based on context
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Continuation decisions
# ---------------------------------------------------------------------------

class ContinuationDecision:
    """Possible decisions the continuation engine can make."""
    ADVANCE_PHASE = "advance_phase"       # Move to next planned phase
    RETRY_PHASE = "retry_phase"           # Retry current phase with modifications
    TUNE_HYPERPARAMS = "tune_hyperparams" # Try hyperparameter variations
    RE_SEARCH = "re_search"               # Search for new papers
    RE_ANALYZE = "re_analyze"             # Re-analyze existing papers
    PIVOT = "pivot"                       # Fundamental strategy change
    COMPLETE = "complete"                 # All phases done, project complete


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_CONTINUATION_SYSTEM_PROMPT = """\
You are a senior research engineer maintaining an ongoing experimental project.
You are reviewing the progress so far and deciding what to do next.

You have access to:
  1. The original research brief (problem statement)
  2. The experimental plan (phases, methods, metrics)
  3. The progress tracker (what's been done, results, observations)
  4. Previous continuation notes (if any)

Your job is to:
  1. Assess the current state of the project
  2. Decide the NEXT ACTION from these options:
     - ADVANCE_PHASE: Move to the next planned phase
     - RETRY_PHASE: Retry current phase with modifications
     - TUNE_HYPERPARAMS: Try hyperparameter variations
     - RE_SEARCH: Search for new papers (current approach isn't working)
     - RE_ANALYZE: Re-analyze papers with different focus
     - PIVOT: Fundamental strategy change needed
     - COMPLETE: All goals achieved
  3. Generate specific, actionable instructions for the next step
  4. Update the progress tracker with your decision

Be precise, evidence-based, and actionable. Reference specific metrics,
phase numbers, and paper findings in your decisions.

Format your response as:

## Decision Summary
**Next Action:** <one of the decisions above>
**Rationale:** <2-3 sentences explaining why>
**Confidence:** <High/Medium/Low>

## Current State Assessment
<What has been done, what worked, what didn't>

## Next Steps
<Detailed, specific instructions for what to do next>

## Updated Progress Notes
<What to add to the progress tracker>

## Hyperparameter Suggestions
<If relevant — specific values to try with rationale>

## Risk Assessment
<What could go wrong with the proposed next step>
"""

_CONTINUATION_USER_TEMPLATE = """\
## Research Brief
{brief_text}

## Experimental Plan (Summary)
{plan_summary}

## Current Progress
{progress_text}

## Previous Continuations
{previous_continuations}

## Papers Used
{papers_info}

Based on all of the above, decide the next action and generate detailed
instructions. Be specific — reference phase numbers, metric values, and
paper findings.
"""


class ContinuationEngine:
    """
    Agentic continuation engine.

    Loads progress.md + context → LLM decides next step → generates
    continuation markdown.

    Usage:
        from resxiv.core import LLMProvider, load_config
        from continuation import ContinuationEngine

        config = load_config()
        llm = LLMProvider.from_config(config, config.continuation.llm)
        engine = ContinuationEngine(llm)

        result = engine.continue_from(
            progress_path="/path/to/progress.md",
            plan_path="/path/to/plan.md",
            brief_text="...",
        )
    """

    def __init__(self, llm_provider):
        """
        Args:
            llm_provider: A core.LLMProvider instance.
        """
        self._llm = llm_provider

    def continue_from(
        self,
        progress_path: str | Path,
        plan_path: str | Path | None = None,
        brief_text: str = "",
        papers_dir: str | Path | None = None,
        previous_continuations: List[str] | None = None,
        output_dir: str | Path | None = None,
    ) -> Dict[str, Any]:
        """
        Generate a continuation from the current project state.

        Args:
            progress_path: Path to the progress.md file.
            plan_path: Path to the experimental plan .md file.
            brief_text: The research brief text (if not in progress.md).
            papers_dir: Directory containing paper analysis files.
            previous_continuations: List of previous continuation markdown texts.
            output_dir: Where to save the continuation file. If None, saves
                       next to the progress file.

        Returns:
            Dict with keys: continuation_path, decision, continuation_text,
            continuation_number.
        """
        progress_path = Path(progress_path)
        if not progress_path.exists():
            raise FileNotFoundError(f"Progress file not found: {progress_path}")

        # Load progress
        progress_text = progress_path.read_text(encoding="utf-8")
        logger.info("Loaded progress.md: %d chars", len(progress_text))

        # Load plan (optional)
        plan_summary = ""
        if plan_path:
            plan_file = Path(plan_path)
            if plan_file.exists():
                plan_text = plan_file.read_text(encoding="utf-8")
                # Truncate plan for context (keep first 8k chars)
                plan_summary = plan_text[:8000]
                if len(plan_text) > 8000:
                    plan_summary += "\n\n[... plan truncated for context ...]"
                logger.info("Loaded plan: %d chars", len(plan_text))

        # Load papers info (optional)
        papers_info = self._load_papers_info(papers_dir) if papers_dir else "Not provided."

        # Load previous continuations
        prev_text = "None — this is the first continuation."
        if previous_continuations:
            prev_parts = []
            for i, cont in enumerate(previous_continuations, 1):
                # Truncate each to 3k chars
                snippet = cont[:3000]
                if len(cont) > 3000:
                    snippet += "\n[... truncated ...]"
                prev_parts.append(f"### Continuation #{i}\n{snippet}")
            prev_text = "\n\n".join(prev_parts)

        # Build prompt
        user_msg = _CONTINUATION_USER_TEMPLATE.format(
            brief_text=brief_text or "(extracted from progress.md above)",
            plan_summary=plan_summary or "(not provided — infer from progress)",
            progress_text=progress_text,
            previous_continuations=prev_text,
            papers_info=papers_info,
        )

        # Generate continuation
        logger.info("Generating continuation...")
        try:
            continuation_text = self._llm.complete(
                _CONTINUATION_SYSTEM_PROMPT, user_msg
            )
        except Exception as e:
            logger.error("Continuation generation failed: %s", e)
            return {"error": str(e)}

        if not continuation_text:
            return {"error": "Empty response from LLM"}

        # Extract decision from response
        decision = self._extract_decision(continuation_text)

        # Determine continuation number
        cont_number = self._get_next_number(progress_path.parent)

        # Build full continuation document
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        full_doc = f"""---
continuation_number: {cont_number}
generated_at: {now}
decision: {decision}
source_progress: {progress_path.name}
---

# Continuation #{cont_number}

> Generated {now} · Decision: **{decision}**

{continuation_text}
"""

        # Save
        if output_dir:
            save_dir = Path(output_dir)
        else:
            save_dir = progress_path.parent
        save_dir.mkdir(parents=True, exist_ok=True)

        filename = f"continuation_{cont_number:03d}.md"
        save_path = save_dir / filename
        save_path.write_text(full_doc, encoding="utf-8")
        logger.info("Continuation saved: %s (decision: %s)", save_path, decision)

        return {
            "continuation_path": save_path,
            "decision": decision,
            "continuation_text": full_doc,
            "continuation_number": cont_number,
        }

    def continue_from_run(
        self,
        run_storage,
        run_id: str,
        brief_text: str = "",
    ) -> Dict[str, Any]:
        """
        Continue from a RunStorage-managed run.

        Args:
            run_storage: A core.RunStorage instance.
            run_id: The UUID of the run.
            brief_text: Override brief text.

        Returns:
            Same as continue_from().
        """
        from resxiv.core.storage import Stage

        # Load progress.md
        try:
            progress_text = run_storage.load_stage_markdown(
                run_id, Stage.RECOMMEND, "progress.md"
            )
        except FileNotFoundError:
            return {"error": "No progress.md found for this run"}

        # Load plan
        plan_text = ""
        try:
            plan_files = run_storage.list_stage_files(
                run_id, Stage.RECOMMEND, suffix=".md"
            )
            for f in plan_files:
                if f.name != "progress.md" and not f.name.startswith("continuation"):
                    plan_text = f.read_text(encoding="utf-8")
                    break
        except Exception:
            pass

        # Load brief
        if not brief_text:
            try:
                brief_data = run_storage.load_brief(run_id)
                brief_text = brief_data.get("root_query_text", "")
            except Exception:
                pass

        # Load previous continuations
        prev_continuations = []
        try:
            cont_files = run_storage.list_stage_files(
                run_id, Stage.CONTINUATION, suffix=".md"
            )
            for f in sorted(cont_files):
                prev_continuations.append(f.read_text(encoding="utf-8"))
        except Exception:
            pass

        # Write progress to a temp location for the engine
        run_dir = run_storage.get_run_dir(run_id)
        stage_dir = run_storage.get_stage_dir(run_id, Stage.RECOMMEND)
        progress_path = stage_dir / "progress.md"
        if not progress_path.exists():
            progress_path.write_text(progress_text, encoding="utf-8")

        result = self.continue_from(
            progress_path=progress_path,
            plan_path=None,  # We'll pass plan as text
            brief_text=brief_text,
            previous_continuations=prev_continuations,
            output_dir=run_storage.get_stage_dir(run_id, Stage.CONTINUATION),
        )

        # Update manifest
        if "error" not in result:
            run_storage.update_manifest(
                run_id,
                continuation_count=(
                    run_storage.get_manifest(run_id).continuation_count + 1
                ),
            )

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_decision(text: str) -> str:
        """Extract the decision from the continuation text."""
        import re
        # Look for "Next Action: XXXXX"
        match = re.search(
            r"\*\*Next Action:\*\*\s*(\w+)",
            text, re.IGNORECASE
        )
        if match:
            action = match.group(1).upper()
            decision_map = {
                "ADVANCE_PHASE": ContinuationDecision.ADVANCE_PHASE,
                "ADVANCE": ContinuationDecision.ADVANCE_PHASE,
                "RETRY_PHASE": ContinuationDecision.RETRY_PHASE,
                "RETRY": ContinuationDecision.RETRY_PHASE,
                "TUNE_HYPERPARAMS": ContinuationDecision.TUNE_HYPERPARAMS,
                "TUNE": ContinuationDecision.TUNE_HYPERPARAMS,
                "RE_SEARCH": ContinuationDecision.RE_SEARCH,
                "RESEARCH": ContinuationDecision.RE_SEARCH,
                "RE_ANALYZE": ContinuationDecision.RE_ANALYZE,
                "REANALYZE": ContinuationDecision.RE_ANALYZE,
                "PIVOT": ContinuationDecision.PIVOT,
                "COMPLETE": ContinuationDecision.COMPLETE,
            }
            return decision_map.get(action, ContinuationDecision.ADVANCE_PHASE)
        return ContinuationDecision.ADVANCE_PHASE

    @staticmethod
    def _get_next_number(directory: Path) -> int:
        """Get the next continuation number."""
        existing = list(directory.glob("continuation_*.md"))
        return len(existing) + 1

    @staticmethod
    def _load_papers_info(papers_dir: str | Path) -> str:
        """Load paper information from a papers directory."""
        papers_dir = Path(papers_dir)
        if not papers_dir.exists():
            return "Papers directory not found."

        lines = []
        for paper_dir in sorted(papers_dir.iterdir()):
            if not paper_dir.is_dir():
                continue
            # Try to load metadata
            meta_path = paper_dir / "metadata.json"
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    title = meta.get("title", paper_dir.name)
                    lines.append(f"- **{title}**")
                except Exception:
                    lines.append(f"- {paper_dir.name}")
            else:
                lines.append(f"- {paper_dir.name}")

            # Check for analysis
            for ext in ("analysis.md", "analysis.txt"):
                ana_path = paper_dir / ext
                if ana_path.exists():
                    text = ana_path.read_text(encoding="utf-8")
                    lines.append(f"  Analysis: {len(text)} chars ({ext})")
                    break

        return "\n".join(lines) if lines else "No papers found."
