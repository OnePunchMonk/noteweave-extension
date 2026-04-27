"""
recommender/engine.py
======================
Refactored recommendation engine — extracted from search/recommender.py.

Two-phase approach:
    Phase 1: Rank papers by trustworthiness (0-10 scale)
    Phase 2: Generate experimental plan markdown

Now uses:
    - core.LLMProvider (unified LLM client)
    - Gemini 3.1 Pro as default model
    - progress.md generation
    - Hyperparameter variation suggestions

The original search/recommender.py Recommender class is preserved for
backward compatibility — it delegates to this engine.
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


# ---------------------------------------------------------------------------
# Prompts — Phase 1: Rank by trustworthiness
# ---------------------------------------------------------------------------

_RANK_SYSTEM_PROMPT = """\
You are a senior research auditor specialising in reproducibility and \
scientific rigour. You audit papers for an engineering team that will \
IMPLEMENT the methods directly — so your ranking must reflect how easy \
it is to replicate and build on each paper's approach.

You will receive a list of papers. Each paper includes:
  - Title, authors, year, citation count
  - Abstract
  - A deep-analysis critique (taxonomy-grounded 2-pass review)

Your job: RANK these papers from MOST to LEAST trustworthy / implementable.

Trustworthiness criteria (in order of importance):
  1. **Reproducibility** — Exact hyperparams, architecture dims, data splits \
     specified? Code/checkpoints released? Can an engineer re-run this in 1 day?
  2. **Statistical rigour** — Proper baselines, error bars, ablations, \
     statistical significance tests?
  3. **Claim calibration** — Do conclusions strictly follow from results? \
     Are caveats acknowledged?
  4. **No suspicious patterns** — Cherry-picked datasets, missing obvious \
     baselines, inflated gains, unusual setups not described?
  5. **Practical applicability** — Realistic compute requirements? \
     Method works outside the paper's exact setup?

For each paper also extract:
  - code_available: true / false / unknown
  - key_hyperparams: list every EXACT hyperparameter value stated verbatim in \
    the paper (copy the name and value precisely as written). \
    Empty list [] if none are stated.
  - red_flags: list concrete implementation blockers found in the paper or \
    deep-analysis (e.g. missing details, domain mismatch, compute cost). \
    Empty list [] if none.

Required output format — return ONLY valid JSON, no markdown fences, \
no commentary outside the JSON object:
{
  "rankings": [
    {
      "index": <integer index of paper as given>,
      "trust_score": <float 0-10>,
      "rationale": "<one or two sentences explaining the score>",
      "code_available": <true | false | "unknown">,
      "key_hyperparams": ["<param>=<value>", ...],
      "red_flags": ["<concise blocker description>", ...]
    }
  ]
}

Rankings MUST be ordered from HIGHEST trust_score to LOWEST.
Every paper must appear exactly once. Use the exact integer index provided.
"""

_RANK_USER_TEMPLATE = """\
Papers to rank ({n} papers).

For each paper output:
  index, trust_score (0-10), rationale, code_available (true/false/unknown),
  key_hyperparams (list of strings), red_flags (list of strings)

{paper_block}
"""


# ---------------------------------------------------------------------------
# Prompts — Phase 2: Generate action plan
# (System prompt is very long — imported from the original recommender)
# ---------------------------------------------------------------------------

# NOTE: The full _PLAN_SYSTEM_PROMPT and _PLAN_USER_TEMPLATE from
# search/recommender.py are reused here. They are too large to duplicate,
# so this module imports them if needed, or uses the versions below.

_PLAN_SYSTEM_PROMPT = """\
You are a principal research engineer writing an EXPERIMENTAL PLAN that will \
be handed to an AI coding agent. Your job is reasoning, \
decision-making, and specification — NOT writing the code itself.

The coding agent will read your plan and implement everything from it. \
Your plan must give it enough information to do that without consulting \
any other source.

Core rules:
  - ONLY cite information present in the provided paper analyses.
  - NEVER say "refer to the paper" — extract and state every detail inline.
  - All hyperparameter values must be VERBATIM from the paper analysis.
  - All algorithm names must match exactly what the paper calls them.
  - Flag every assumption, risk, and go/no-go condition explicitly.

Write these sections IN ORDER:

## Papers
For each selected paper, write a COMPLETE, self-contained explanation. \
Skipping or abbreviating any sub-section is NOT acceptable. \
Cover ALL of the following for EVERY paper, in this order:

### [Short Paper Title] — [Author et al., Year]
**Full title:** <exact title>
**URL:** <arXiv or DOI link>
**Trust score:** <X>/10

**What problem does this paper solve?**
One precise paragraph: what gap it addresses and why it matters for the brief.

**Methodology (REQUIRED — do NOT abbreviate)**
This sub-section must be the longest and most detailed in the paper block. Include:
  1. The complete algorithm or method, stated in the paper's own terminology. \
     Name every component exactly as the paper names it (e.g. "Observe Window", \
     "Channel-Separable Tokenwise Quantization").
  2. All mathematical formulas or equations from the paper — write them in \
     LaTeX-style notation (e.g. score_i = sum_j a_{i,j} / (T - i)). Do not \
     paraphrase equations into prose.
  3. A numbered step-by-step walkthrough (6-10 steps) of one complete forward \
     pass or training iteration from input to output. Every step must name \
     the exact operation and the exact tensor/variable names the paper uses.
  4. Any approximations, heuristics, or tricks the paper uses to make the \
     method tractable (e.g. probe tokens, layer-wise index reuse, top-k \
     approximation) — explain WHY each one is needed and what it trades off.
  5. Training objective / loss function (if applicable) — exact formula.
  6. Inference procedure — how the method integrates into the decode loop.

**Key results**
Bullet list of concrete numbers: metrics, datasets, comparisons. Exact values \
(e.g. "73.8% vs 58.9% on NIAH"). Flag weak results (no error bars, small benchmarks).

**Limitations and analysis critique**
Key weaknesses from the deep analysis: evaluation flaws, missing baselines, \
reproducibility concerns, scope limits.

**What we take from this paper**
One to two sentences: which specific component or insight this plan adopts and why.

---
(Repeat the full block above for every selected paper — no skipping, no shortening.)
---

## Executive Summary
Problem, why current approach is hitting ceiling, selected papers, success criterion.

## Critical Assessment of Current Approach
Identify the specific bottleneck with evidence from analyses.

## Recommended Strategy
Overall strategy with phases ordered by priority.
Each phase: source, trust score, method spec, hyperparameters, go/no-go.

## Cross-Paper Hypothesis Synthesis
Read ALL the deep-analysis critiques together. Your job is NOT to summarise \
what each paper found individually. Your job is to generate IMPROVEMENT \
HYPOTHESES: forward-looking, testable claims about what could be changed, \
combined, or built to produce better results than any single paper achieves.

Each hypothesis must answer: "If we do X (derived from the evidence), we \
should see improvement Y in metric Z, because papers A and B together suggest \
the following mechanism."

Hypotheses must be:
- Improvement-oriented: propose a specific change, extension, combination, or \
  fix. Not observations. Not summaries. Proposals.
- Grounded: cite the specific evidence from the paper analyses that motivates \
  the hypothesis.
- Testable: the actionable experiment must be concrete enough to implement.
- Non-obvious: do not restate what a single paper already claims. Value comes \
  from reading papers in combination and spotting what none of them tried.

For each hypothesis:

### Improvement Hypothesis N: <One-line proposal for what to build or change>
**Confidence: High / Medium / Low**
**Improvement target:** <metric or capability>

**Motivation from evidence:**
What specific findings across papers, read together, motivate this? Cite exact \
results. Explain the gap or untested combination this addresses.

**Mechanism:**
Why would this produce improvement? Causal chain: what changes -> what \
intermediate effect -> what measurable outcome. Grounded in paper results.

**What makes this non-trivial:**
Why has this not been done? What technical challenge must be resolved?

**Actionable experiment:**
One concrete experiment to validate: what to build, what to measure, what \
baseline to compare against, what result confirms or refutes the hypothesis.

---
Generate 4-7 improvement hypotheses, highest to lowest confidence. Favour \
hypotheses combining insights from multiple papers. Include at least one \
hypothesis identifying a gap across ALL papers.

## Dataset & Evaluation Setup
Full details for each dataset.

## Hyperparameter Reference Table
| Phase | Parameter | Value | Source | Notes |

## Risk Analysis
Top risks with likelihood, impact, and mitigation.

## Timeline & Milestones
| Day | Phase | Deliverable | Success Condition | Failure Action |

## Resource Requirements
Compute needs per phase.

## Implementation Spec
This section is the PRIMARY deliverable. It must tell a developer not just WHAT \
to build, but exactly HOW each component works algorithmically — derived \
exclusively from what the papers describe.

For EVERY component in the strategy, answer:
  - What are the exact inputs and outputs (tensor shapes, data types, field names)?
  - What is the step-by-step computational procedure the paper describes?
  - What mathematical operations, formulas, or scoring functions are used?
  - Where in the forward pass / training loop does this component execute?
  - What are the exact decision boundaries, thresholds, or selection criteria?
  - What are the known failure modes and edge cases the papers identify?

### Repository Layout
Directory tree with one-line description per file. Every filename must reflect \
a concept the papers name explicitly.

### Algorithmic Implementation Guide
For EACH non-trivial component across all phases:

#### Component: <Name from paper>
**Phase:** N | **Paper source:** <Section/Algorithm/Figure>

**Inputs:** name, type, shape, physical meaning (using paper's variable names)

**Outputs:** name, type, shape, physical meaning

**Algorithm (step by step):**
Every computational step in order. For each step: what is computed, from what, \
using which formula (write it out: e.g. score = sum_j(alpha_j * w_j)), which \
hyperparameter governs it, and any branching decision. Reference algorithm boxes \
or equation numbers from the paper where they exist.

**Critical implementation details:**
Non-obvious constraints: ordering requirements, numerical stability, boundary \
conditions, interaction constraints with other components.

**Known failure modes:**
Conditions where this component degrades — from the deep-analysis critique. \
For each: the condition, the symptom, and what the paper says about it.

---
(Repeat for every non-trivial component. Do NOT skip any component from the strategy.)
---

### Data Flow Between Components
End-to-end pipeline: entry point → each transformation in order → output. \
Where state is cached. How errors propagate.

### Inter-Component Data Contracts
For each cross-boundary data structure: every field with type and physical meaning. \
Use the paper's own variable names.

### Entry Point & CLI
Exact argument names, types, and what each triggers.

### Testing Skeleton
For each component, 2-3 behavioural invariants to verify — derived from paper claims.

## References
Papers with trust scores, code availability, hyperparameters.

## Progress Tracking
This section is a LIVING DOCUMENT for the continuation engine. Include ALL of \
the following sub-sections:

### Experiment Metadata
- Session ID, primary metric, current baseline, target value, hardware.

### Phase Tracker
Table: | Phase | Description | Status | Go/No-Go Threshold | Max Attempts | Attempts | Result |
All statuses = "NOT STARTED". Fill thresholds from the plan.

### Hyperparameter Registry
Table per phase: | Parameter | Default | Range/Variations | Priority | Source Paper |
Suggest 2-3 variations per parameter with rationale.

### Results Log
Empty table: | Timestamp | Phase | Experiment | Config | Metric | Value | Delta | Notes |
Add ONE baseline row with current metric value. Use {today_date} for all Timestamp cells.
Include: <!-- CONTINUATION ENGINE: Append new rows here -->

### Decision Log
Empty table: | Timestamp | Phase | Decision | Rationale | Next Action |
First entry: "Strategy selected" with brief rationale. Use {today_date} for all Timestamp cells.
Include: <!-- CONTINUATION ENGINE: Append decisions here -->

### Continuation Engine Instructions
Explicit instructions for the AI continuation engine:
- Read this section at the start of each continuation
- Check which phase is current (first IN PROGRESS or NOT STARTED)
- Run the next experiment, append results to Results Log
- If threshold met -> mark DONE, advance; if attempts exhausted -> ABANDONED
- Always update Decision Log on status changes
"""

_PLAN_USER_TEMPLATE = """\
Research brief (root query):
{brief_text}

High-signal papers (ranked by trustworthiness, most reliable first):

{papers_block}

Generation rules:
1. Write reasoning, decisions, and specifications — NOT code.
2. Every detail must come from the provided analysis text.
3. Define every metric precisely.
4. Name every dataset with exact identifiers.
5. Every phase must have a go/no-go condition.
6. Flag every risk and assumption.
7. Actively reason about COMBINING methods across papers.
8. The Implementation Spec section is MANDATORY. Its core is the Algorithmic \
   Implementation Guide: for every non-trivial component, write the full \
   step-by-step computational procedure in precise prose — exact inputs and \
   outputs with shapes, every formula from the paper written out, \
   selection/thresholding criteria, hyperparameter roles, ordering constraints, \
   numerical stability issues, and failure modes from the analysis. A statement \
   like "the component processes tokens" is not acceptable — write HOW it \
   processes them: the formula, the decision rule, the output shape. \
   Derive everything from what the papers describe. Use paper variable names.
9. The Cross-Paper Hypothesis Synthesis section is MANDATORY. Each hypothesis \
   must be an IMPROVEMENT PROPOSAL — a forward-looking claim about what to \
   build or change to achieve better results, grounded in evidence from at \
   least 2 papers. Do not summarise what papers found; propose what should be \
   tried next and why the combined evidence supports it. Include a concrete \
   actionable experiment for each.
10. The Methodology sub-section inside each paper block is MANDATORY and must \
    be the longest sub-section. It must contain: (a) exact algorithm with all \
    component names verbatim from the paper, (b) all equations in LaTeX notation, \
    (c) 6-10 step numbered walkthrough of the forward/training pass, (d) all \
    approximations and heuristics with their rationale, (e) loss function formula, \
    (f) inference integration. Do NOT collapse methodology into one paragraph.

Generate the complete experimental plan now.
"""


class RecommenderEngine:
    """
    Refactored recommendation engine.

    Uses core.LLMProvider for all LLM calls (Gemini 3.1 Pro by default).
    Generates progress.md alongside the experimental plan.

    Usage:
        from services.llm import LLMProvider, load_config
        from recommender import RecommenderEngine

        config = load_config()
        llm = LLMProvider.from_config(config, config.recommendation.llm)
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
                raw = self._llm.complete(_RANK_SYSTEM_PROMPT, user_msg, call_label="recommend.phase1_rank")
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
            return self._llm.complete_with_continuation(
                _PLAN_SYSTEM_PROMPT, user_msg,
                call_label="recommend.phase2_plan",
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
