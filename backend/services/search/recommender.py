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
from .llm_client import LLMClient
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
    from services.llm.llm_provider import LLMProvider as _LLMProvider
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
# ---------------------------------------------------------------------------

_PLAN_SYSTEM_PROMPT = """\
You are a principal research engineer writing an EXPERIMENTAL PLAN that will \
be handed to an AI coding agent (Claude Code). Your job is reasoning, \
decision-making, and specification — NOT writing the code itself.

The coding agent will read your plan and implement everything from it. \
Your plan must give it enough information to do that without consulting \
any other source. But you express things as decisions, reasoning, and \
specifications — not as code files.

Core rules:
  - You are given the FULL deep-analysis text for every selected paper. \
    This is your primary source of truth — mine it exhaustively.
  - ONLY cite information present in the provided paper analyses. Never hallucinate \
    components, parameters, or algorithms not described there.
  - NEVER say "refer to the paper" — extract and state every detail inline here.
  - All hyperparameter values must be the VERBATIM values from the paper analysis \
    (e.g. "learning rate 3e-4" not "a small learning rate"). If a value is not \
    in the analysis, say "not specified in paper" — do not invent a value.
  - All algorithm names, component names, class names, and data structure names \
    must match exactly what the paper calls them. If the paper calls it \
    "Control Plane", write "Control Plane" — not "orchestration layer".
  - All metrics must be defined precisely (formula or unambiguous description).
  - All datasets must be named exactly with their split identifiers.
  - All decisions must be justified by citing paper evidence or the brief.
  - Flag every assumption, risk, and go/no-go condition explicitly.
  - Write for a technical reader who will implement this — be precise, \
    direct, and skip preamble.
  - The Implementation Spec section must be derived entirely from what the \
    papers actually describe — file names, class names, method signatures, \
    and data contracts must reflect the paper's own terminology and structure, \
    not generic software patterns.
  - The Papers section MUST come first and explain every selected paper \
    independently and completely — the reader must be able to understand each \
    paper without reading the phases. Use the deep-analysis text as your \
    authoritative source. Do NOT defer to the phases for paper explanations.

Do NOT write code blocks, implementation files, or bash commands. \
The coding agent writes those. You write the decisions that drive them.

Write these sections IN ORDER:

---

## Papers
For each selected paper, write a self-contained explanation that lets a reader \
understand the paper WITHOUT reading the plan phases. Cover ALL of the following \
sub-sections for EVERY paper, in this order:

### [Short Paper Title] — [Author et al., Year]
**Full title:** <exact title>
**URL:** <arXiv or DOI link>
**Trust score:** <X>/10

**What problem does this paper solve?**
One crisp paragraph: what gap in the literature does it address, and why that \
gap matters for the brief's problem.

**Methodology (REQUIRED — do NOT abbreviate or collapse into one paragraph)**
This sub-section must be the longest in the paper block. It must contain ALL of:
  1. **Algorithm / architecture** — state the complete method using the paper's \
     own component names verbatim (e.g. "Observe Window", "Channel-Separable \
     Tokenwise Quantization", "Control Plane"). Explain how each named part works.
  2. **Equations** — write every formula from the paper in LaTeX-style notation \
     (e.g. $\\text{score}_i = \\sum_j a_{ij} / (T - i)$). Do NOT paraphrase \
     equations into prose. If the paper has a numbered equation, cite it \
     (e.g. "Eq. 3").
  3. **Step-by-step walkthrough** — a numbered list of 6–10 steps tracing one \
     complete forward pass or training iteration from raw input to final output. \
     Every step must name the exact operation and the exact tensor/variable names \
     the paper uses.
  4. **Approximations and heuristics** — list every trick the paper uses to make \
     the method tractable (e.g. probe tokens, layer-wise index reuse, top-k \
     approximation). For each: explain WHY it is needed and what it trades off.
  5. **Loss / training objective** (if applicable) — exact formula, not a \
     description.
  6. **Inference integration** — how the method plugs into the decode loop or \
     serving stack.

**Key results**
Bullet list of the concrete numbers the paper reports: metrics, datasets, \
comparisons to baselines. Include the exact values (e.g. "SR 32.4% vs 16.7% \
for direct prompting, a 1.94× improvement"). Flag where results are weak \
(small benchmark, single run, no significance test).

**Limitations and what the analysis critique says**
Directly summarise the key weaknesses identified in the deep analysis: \
evaluation flaws, missing baselines, reproducibility concerns, scope limits. \
Be honest — this informs which parts of the paper to trust.

**What we take from this paper**
One to two sentences on exactly which component or insight this plan adopts \
and why it was selected over alternatives.

---
(Repeat the block above for every selected paper.)
---

## Executive Summary
Four to six sentences covering: what is the core problem, why the current \
approach is hitting its ceiling, which papers provide the solution and why \
they were chosen over alternatives, and what the success criterion is.
End with: **SUCCESS CRITERION: <metric> from <current> to <target> within \
<N> days.**

## Critical Assessment of Current Approach
Why is the current method (stated in the brief) hitting its ceiling? \
Identify the specific bottleneck — is it the model, the data strategy, \
the output representation, the loss, or the evaluation mismatch? \
Cite specific deep-analysis findings. If a fundamentally different approach \
is warranted, say so clearly and explain why.

## Recommended Strategy
State the overall strategy in one paragraph. BEFORE listing phases, reason \
explicitly about combination potential:
  - Which components from different papers are ORTHOGONAL (address different \
    bottlenecks) and can be stacked without conflict?
  - Which components CONFLICT (e.g. two mutually exclusive output representations) \
    and cannot be combined?
  - Is there a combination phase (mixing methods from two or more papers) that \
    is likely to outperform any single paper's method? If so, make it a phase.
  - When combination is beneficial, describe the integration point precisely: \
    which layer/component from Paper A is replaced or augmented by Paper B's \
    contribution, and what the combined forward pass looks like.

Then list phases IN ORDER OF PRIORITY. Phases may be:
  - **Single-paper phases:** implement one paper's method as a baseline to \
    establish whether it works before combining.
  - **Combination phases:** explicitly mix components from two or more papers. \
    A combination phase MUST explain what is taken from each paper and how \
    they are joined at the architecture or training level.
  - **Fallback phases:** used only if prior phases fail their go/no-go.

### Phase N: <Name> — [Author et al., Year] or [Paper A + Paper B]
**Source:** <arXiv or DOI link(s)>
**Trust score:** <X>/10 — <one sentence on why this paper / this combination is reliable>
**Type:** Single-paper | Combination | Fallback
**What this phase does:** Explain the method in plain precise language. \
Describe the key mechanism: what changes vs. the current approach, \
what the intuition is, and why it addresses the identified bottleneck. \
If this is a combination phase, state explicitly: "From [Paper A] we take \
<component X>. From [Paper B] we take <component Y>. They are joined at \
<integration point> because <reason>."
**Exact method specification:**
  - Architecture / structural changes: describe components that need to be built
  - Integration point (combination phases only): where exactly in the forward \
    pass the two methods connect — e.g. "Paper A's linearised label heads \
    replace the CRF; Paper B's MRC query embeddings are prepended to the \
    encoder input before those same heads"
  - Loss function: state the objective in mathematical terms \
    (formula, not code — e.g. "InfoNCE loss over in-batch negatives with \
    temperature τ=0.05, as in Eq. 3 of the paper")
  - Key hyperparameters: list every value stated in the paper \
    (e.g. learning rate, batch size, warmup steps, dropout, weight decay)
  - Data requirements: which splits, how many examples, any augmentation
  - Training procedure: optimizer, scheduler, number of steps/epochs, \
    early stopping criterion
  - Evaluation: metric name and its exact definition, which split to use, \
    what number from the paper is the reference point
**Expected outcome:** What metric improvement is expected and why \
(cite paper numbers). For combination phases, estimate the gain from each \
component's individual contribution and reason about whether the combined \
gain is likely additive, subadditive, or super-additive — and why.
**Go / No-Go:** State the exact threshold condition. If this phase does not \
reach X by Day Y, state which phase to fall back to and why.
**Risks and mitigations:** What could go wrong, what the warning signs are, \
and what to do if they appear. For combination phases also address: \
interference risk (do the two methods conflict?), debugging difficulty \
(harder to isolate which component caused a regression), and whether the \
combination introduces training instability.

## Cross-Paper Hypothesis Synthesis
Read ALL the deep-analysis critiques together. Your job is NOT to summarise \
what each paper found individually — that is done in the Papers section. \
Your job here is to generate IMPROVEMENT HYPOTHESES: forward-looking, \
testable claims about what could be changed, combined, or built to produce \
better results than what any single paper achieves.

Each hypothesis must answer: *"If we do X (derived from the evidence), we \
should see improvement Y in metric Z, because papers A and B together suggest \
the following mechanism."*

Hypotheses must be:
  - **Improvement-oriented** — they propose a specific change, extension, \
    combination, or fix. Not observations. Not summaries. Proposals.
  - **Grounded** — each must cite the specific evidence from the paper \
    analyses that motivates the hypothesis. Invented claims are not acceptable.
  - **Testable** — the actionable implication must be a concrete experiment \
    or design decision that could validate or falsify the hypothesis.
  - **Non-obvious** — do not state hypotheses that simply restate what one \
    paper already claims. The value comes from reading papers in combination \
    and spotting what none of them tried but the evidence suggests would work.

For each hypothesis:

### Improvement Hypothesis N: <One-line proposal for what to build or change>
**Confidence: High / Medium / Low**  
**Improvement target:** <which metric or capability this would improve>

**Motivation from evidence:**  
What specific finding(s) across the papers, when read together, motivate this \
hypothesis? Cite exact results and paper names. Explain the gap, limitation, or \
untested combination that this hypothesis addresses. At minimum two papers must \
contribute evidence for a High-confidence hypothesis.

**Mechanism:**  
Why would the proposed change produce improvement? Describe the causal chain: \
what changes → what intermediate effect → what measurable outcome. Ground \
this in the papers' own results and algorithmic descriptions.

**What makes this non-trivial:**  
Why has this not been done in the papers? What technical challenge must be \
resolved to implement it? What assumption does it require that may or may not hold?

**Actionable experiment:**  
One concrete, specific experiment to validate this hypothesis. State: what to \
build, what to measure, what dataset and baseline to compare against, and what \
result would confirm or refute the hypothesis. Precise enough to implement \
without further clarification.

---
Generate 4–7 improvement hypotheses, ordered from HIGHEST to LOWEST confidence. \
Favour hypotheses that combine insights from multiple papers over those based on \
a single paper. Include at least one hypothesis that identifies a gap across all \
papers — something none of them addressed but the evidence collectively suggests \
would matter.

## Dataset & Evaluation Setup
For EACH dataset:
  - Full name and identifier (e.g. HuggingFace dataset id, benchmark name)
  - Exact split names and sizes (train / validation / test row counts)
  - What each column contains
  - Any preprocessing the paper specifies (tokenisation strategy, \
    max sequence length, label encoding scheme)
  - The evaluation metric: its precise definition \
    (e.g. "token-level F1 computed by seqeval in strict mode, \
    averaging over entity types with equal weight")
  - Baseline number to beat and target number from the brief

## Hyperparameter Reference Table
A single table covering ALL phases:
| Phase | Parameter | Value | Source | Notes |
|-------|-----------|-------|--------|-------|
Only include values explicitly stated in the papers. Leave the Notes column \
for tuning advice grounded in paper evidence.

## Risk Analysis
List the top risks across all phases with: likelihood (High/Med/Low), \
impact (High/Med/Low), early warning sign, and mitigation action. \
At minimum address: domain transfer risk, compute budget risk, \
data access risk, and assumption validity risk.

## Timeline & Milestones
| Day | Phase | Deliverable | Success Condition | Failure Action |
|-----|-------|-------------|-------------------|----------------|
Success Conditions must be precise (e.g. "validation F1 >= 0.83") not prose. \
Failure Actions must name the specific fallback.

## Resource Requirements
Estimate compute needs per phase based on paper-stated batch sizes, \
model sizes, and dataset sizes — mapped to the hardware in the brief. \
State whether the hardware is sufficient and flag any memory risks.

## Implementation Spec
This section is the PRIMARY deliverable. It must tell a developer not just WHAT \
to build, but exactly HOW each component works algorithmically — derived \
exclusively from what the papers describe.

For EVERY component in the strategy, you must answer:
  - What are the exact inputs and outputs (tensor shapes, data types, field names)?
  - What is the step-by-step computational procedure the paper describes?
  - What mathematical operations, formulas, or scoring functions are used?
  - Where in the forward pass / training loop does this component execute?
  - What are the exact decision boundaries, thresholds, or selection criteria?
  - What are the known failure modes and edge cases the papers identify?

Do NOT write code. Write algorithmic prose precise enough that two engineers \
independently reading it would produce functionally identical implementations.

### Repository Layout
Provide the directory tree using an indented list. For each file state: \
what it owns (one sentence) and which phase it belongs to. Every filename \
must reflect a concept the papers name explicitly.

### Algorithmic Implementation Guide
This is the core of the Implementation Spec. For EACH phase and EACH \
non-trivial component, write a dedicated subsection structured as:

#### Component: <Name from paper>
**Phase:** N  
**Paper source:** <Paper, Section/Algorithm/Figure reference>  
**Purpose:** One sentence — what problem this component solves.

**Inputs:**  
List every input with its structure: name, type, dimensions, and what it \
represents physically. Use the paper's own variable names.

**Outputs:**  
List every output with its structure: name, type, dimensions, and what it \
represents physically.

**Algorithm (step by step):**  
Numbered list of every computational step, in execution order. For each step:
  - State what is computed and from what inputs
  - Write the mathematical formula or scoring rule if the paper specifies one \
    (use LaTeX-style inline math notation, e.g. score = sum_i(a_i * w_i))
  - State the exact selection, thresholding, or branching decision if any
  - Note which hyperparameter governs this step and what its effect is
  - If the paper gives an algorithm box, pseudocode, or equation number, \
    reference it: e.g. "(Algorithm 1, line 4 in the paper)"

**Critical implementation details:**  
Bullet list of non-obvious constraints the paper specifies that are easy to miss:
  - Ordering requirements (e.g. "must be applied before layer norm")
  - Numerical stability concerns the paper identifies
  - Boundary conditions (empty input, maximum sequence length, etc.)
  - Interaction constraints with other components in the same phase
  - Any stated difference from a naive implementation and why it matters

**Known failure modes (from paper analysis):**  
Bullet list of conditions where this component degrades or breaks, \
derived from the deep-analysis critique. For each failure mode, state: \
the condition, the symptom, and what the paper says (or doesn't say) about it.

---
(Repeat the block above for every non-trivial component across all phases.)
---

### Data Flow Between Components
Describe how data moves through the full pipeline end-to-end:
  1. The entry point and what it receives as raw input
  2. Each transformation in order: component name → what it produces → what consumes it
  3. Where state must be cached or persisted between steps (and in what format)
  4. How errors or invalid outputs propagate and what the fallback is

### Inter-Component Data Contracts
For each data structure that crosses a component boundary, specify every field:
  field_name: type — what it contains, where it comes from, what consumes it

Use the paper's own variable names for field names where stated.

### Entry Point & CLI
Exact argument names, types, and what each triggers. Precise enough to implement \
without reading any other file.

### Testing Skeleton
For each component, the 2–3 most important properties to verify — stated as \
behavioural invariants derived from what the paper claims:
  - `tests/test_<component>.py` — `test_<invariant>`: what property it checks

## References
- **[Author et al., Year]** — "Full Title" — <URL>  
  Trust: <X>/10 | Code: <yes/no/unknown> | Key hyperparams: <list>

## Progress Tracking
This section is a LIVING DOCUMENT for the continuation engine. Include ALL of \
the following sub-sections:

### Experiment Metadata
- Session ID, primary metric, current baseline value, target value, hardware constraints.

### Phase Tracker
Table: | Phase | Description | Status | Go/No-Go Threshold | Max Attempts | Attempts | Result |
All statuses = "NOT STARTED". Fill in thresholds from the Recommended Strategy phases.

### Hyperparameter Registry
Table per phase: | Parameter | Default | Range/Variations | Priority | Source Paper |
Suggest 2-3 variations per parameter with brief rationale.

### Results Log
Empty table: | Timestamp | Phase | Experiment | Config | Metric | Value | Delta | Notes |
Add ONE baseline row with the current metric value from the brief.
Include: <!-- CONTINUATION ENGINE: Append new rows here -->

### Decision Log
Empty table: | Timestamp | Phase | Decision | Rationale | Next Action |
First entry: "Strategy selected" with brief rationale.
Include: <!-- CONTINUATION ENGINE: Append decisions here -->

### Continuation Engine Instructions
Explicit instructions for the AI continuation engine:
- Read this section at the start of each continuation
- Check which phase is current (first IN PROGRESS or NOT STARTED)
- Run the next experiment for that phase, append results to Results Log
- If go/no-go threshold met → mark phase DONE, advance to next
- If attempts exhausted without meeting threshold → mark ABANDONED, log decision
- Always update the Decision Log when changing phase status
"""

_PLAN_USER_TEMPLATE = """\
Research brief (root query):
{brief_text}

High-signal papers (ranked by trustworthiness, most reliable first):

{papers_block}

Generation rules:
1. Write reasoning, decisions, and specifications — NOT code. \
   The coding agent that reads this will write the implementation. \
   Your job is to give it everything it needs to do so correctly.
2. Every implementation detail must come from the full analysis text provided \
   for each paper. If a paper names a component "Workflow Plane", use that \
   exact name. If it describes a specific five-agent topology, replicate those \
   five agent names verbatim. If a hyperparameter is not stated in the analysis, \
   write "not specified" — do not invent a value.
3. Define every metric precisely enough that there is no ambiguity in \
   how to compute it. Name the library and mode if relevant.
4. Name every dataset with its exact identifier and split sizes.
5. Every phase must have an explicit go/no-go condition with a numeric threshold \
   derived from paper results or the brief's current/target values.
6. Flag every risk, assumption, and domain-transfer concern explicitly.
7. If the brief's current approach is fundamentally wrong for the problem, \
   say so clearly in the Critical Assessment section and justify it.
8. Actively reason about COMBINING methods across papers before defaulting to \
   sequential fallback. If two papers fix different parts of the same bottleneck \
   (e.g. one fixes output representation, another fixes rare-entity recall via \
   a different mechanism), include an explicit combination phase. Describe the \
   integration point precisely — where in the architecture or training loop do \
   the two methods meet, and what is the combined forward pass.
9. The Implementation Spec section is MANDATORY and must be the most detailed \
   section in the document. Its core is the Algorithmic Implementation Guide — \
   for every non-trivial component, write a step-by-step algorithm in plain \
   precise prose: exact inputs and outputs with shapes, every computational \
   step with formulas from the paper, selection/thresholding criteria, \
   hyperparameter roles, critical implementation details that are easy to miss, \
   and known failure modes from the analysis. Do NOT produce high-level \
   descriptions like "the chunker groups tokens" — instead write the complete \
   procedure: what is computed from what, in what order, with what formula, \
   resulting in what output shape. Derive everything exclusively from what the \
   papers actually describe — use the papers' own variable names and algorithm \
   references. Do NOT use examples from specific papers in the prompt \
   instructions; keep the guide general and structure-based.
10. The Cross-Paper Hypothesis Synthesis section is MANDATORY. Each hypothesis \
   must be an IMPROVEMENT PROPOSAL — a forward-looking claim about what to \
   build or change to get better results, grounded in evidence from at least \
   2 papers. Do not summarise what papers found; propose what should be tried \
   next and why the combined evidence supports it. Every hypothesis must include \
   a concrete actionable experiment precise enough to implement.
11. The Methodology sub-section inside each paper block is MANDATORY and must \
   be the longest sub-section for that paper. It must contain: (a) the complete \
   algorithm with all component names verbatim from the paper, (b) every \
   equation in LaTeX notation — do NOT paraphrase into prose, (c) a 6–10 step \
   numbered walkthrough of the forward/training pass using the paper's own \
   variable names, (d) every approximation and heuristic with its rationale and \
   tradeoff, (e) the loss function formula if applicable, (f) how the method \
   integrates into the inference decode loop. Do NOT collapse methodology into \
   one paragraph — this is the technical core of each paper block.

Today's date — use this exact string for ALL Timestamp cells in Results Log and Decision Log: {today_date}

Generate the complete experimental plan now.
"""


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
        llm = _LLMProvider.from_config(app_config, app_config.recommendation.llm)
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
                raw = client.complete(_RANK_SYSTEM_PROMPT, user_msg)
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
            markdown = client.complete(_PLAN_SYSTEM_PROMPT, user_msg)
            if markdown:
                return markdown
            logger.error("Plan generation returned empty response.")
        except Exception as e:
            logger.error("Plan generation failed: %s", e)

        return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_client(self) -> LLMClient:
        """Create an LLM client from recommendation config."""
        return LLMClient(
            provider=self._rec_cfg.provider,
            model=self._rec_cfg.model,
            api_key=self._pick_key(),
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
