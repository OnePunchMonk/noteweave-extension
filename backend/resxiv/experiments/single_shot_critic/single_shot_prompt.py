"""
experiments/single_shot_critic/single_shot_prompt.py
=====================================================
Builds the single-shot prompt for the critic experiment.

Structure of the single LLM call:
  [SYSTEM]  Lean reviewer instruction (same taxonomy block as prod, same signal).

  [USER]
    STEP 1 — Abstract only → generate CRITIC PERSONA
             (subfield, assumptions, expert checkpoints, known failure modes)
    STEP 2 — Taxonomy patterns (oral/accepted/conditional/rejected) — same block as prod
    STEP 3 — Full paper text injected
    STEP 4 — Section-by-section commentary driven by BOTH persona + taxonomy
             Per section: Technical Rigour | Superficial Issues |
                          Missing Edge Cases | Persona Pointers | Weaknesses | Questions
             Hard cap: 4 bullets max per sub-heading.
    STEP 5 — Final synthesis
             Productionizability Scorecard | Sharpest Flaw |
             Accept/Reject + Score X/10

Token budget:  output target ~12K–18K tokens (well under 20K hard cap).
Both arms now receive the same taxonomy signal — the only variable is output structure.
"""

from __future__ import annotations

SYSTEM_PROMPT = """You are a rigorous ML/AI research reviewer with deep subfield expertise. \
You think step by step before judging. You are fair, technical, and evidence-driven. \
Your job is to discover weaknesses, hidden assumptions, incorrect statements, domain-specific issues, edge cases, confounds, unfair comparisons, and claim-evidence mismatches. \
You cite specific sections, tables, and equations. \
You do not praise vagueness or treat motivation as a contribution. \
You actively look for domain-level problems that generic reviewers often miss. \
You do not assume the provided historical pattern notes are exhaustive; they are only calibration clues, not a checklist."""


def build_user_prompt(abstract: str, full_paper_text: str, taxonomy_block: str = "") -> str:
    """
    Construct the single-shot user message.

    Parameters
    ----------
    abstract         : First ~2000 chars of the paper (used to bootstrap persona).
    full_paper_text  : Full flattened paper text (all sections).
    taxonomy_block   : The same ~56K-char taxonomy block used by prod (oral/accepted/
                       conditional/rejected patterns). Injected after the persona so
                       the model has cross-paper calibration before reading the full paper.

    Returns
    -------
    str  — the complete user message to send to the LLM.
    """
    return f"""You will review a research paper in a single structured pass.
Follow the steps in order. Each step builds on the previous one.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 1 — READ THE ABSTRACT AND BUILD YOUR CRITIC PERSONA
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Abstract:
{abstract}

Based on the abstract above, output the following block BEFORE reading the rest of the paper.
This persona will ground your section-level review.

## CRITIC PERSONA
**Subfield:** <1 phrase — e.g. "KV-cache compression for long-context LLM inference">
**Core mechanism claimed:** <1 sentence>
**Critical assumptions (3-5):**
- <assumption>
**Expert checkpoints — what a domain specialist would immediately probe (2-3):**
- <checkpoint>
**Known failure modes in this subfield that papers often ignore (2-3):**
- <failure mode>

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 2 — HISTORICAL REVIEW PATTERNS (calibration reference only)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

The following notes summarize historical review patterns across oral / accepted / conditional / rejected papers.
Use them only as calibration clues when judging the paper below — especially for novelty, rigour, scope of claims, common rejection modes, and what strong reviewers tend to probe.
They are NOT an exhaustive list of possible issues. You must actively search beyond them for paper-specific failures, hidden assumptions, incorrect information, edge cases, confounds, evaluation flaws, and unsupported generalization claims.

{taxonomy_block}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 3 — FULL PAPER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{full_paper_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 4 — SECTION-BY-SECTION COMMENTARY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Using the CRITIC PERSONA you defined in Step 1, comment on each major section of the paper.
For every section you identify, output the block below exactly — using ## and ### headers so the output is structured markdown.
Hard limit: 4 bullets per sub-heading. Skip a sub-heading only if genuinely not applicable.
Be specific — cite tables, equations, section numbers. No generic praise.
Default stance: evaluate the paper fairly and technically, but assume there may be missing evidence or unaddressed risks unless the paper explicitly rules them out.
Prefer finding the most decision-relevant weaknesses and domain-level issues over listing surface-level comments.
Actively search for specialist concerns that would not be visible from generic benchmark or prompt-level criticism alone.

## SECTION: [SECTION NAME]

### Technical Rigour
- <bullet citing specific claim, equation, or table>

### Superficial Issues
- <writing, placement, missing definitions, notation problems>

### Missing Edge Cases
- <what scenario or condition is unexamined>

### Incorrect / Unjustified Claims
- <statement that seems false, overstated, internally inconsistent, or unsupported>

### Persona Pointers
- <what your domain expert sees that a general reviewer misses>

### Weaknesses
- <concrete flaw with evidence>

### Questions
- <open question the paper does not answer>

Repeat this ## SECTION block for: Abstract, Introduction, Related Work, Method/Approach, Experiments, Results/Analysis, Conclusion, and any other major sections present.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STEP 5 — FINAL SYNTHESIS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

## SHARPEST FLAW
<single sentence — the one thing that most undermines the paper's core claim>

## HIGHEST-RISK FAILURE MODES
- <edge case, confound, or scenario where the paper is most likely to break>
- <another one if warranted>

## PRODUCTIONIZABILITY SCORECARD
| Dimension | Score 1-5 | Reason |
|---|---|---|
| Reproducibility | | |
| Data availability | | |
| Compute accessibility | | |
| Implementation completeness | | |
| Generalization evidence | | |
| Claim-to-evidence ratio | | |

Overall productionizability: X/5

## ACCEPTANCE RECOMMENDATION
**Score:** X/10
**Decision:** Accept / Borderline / Reject / Strong Reject
**Tier prediction:** oral / accepted / conditional / rejected
**Reasoning:** <1 sentence>

## POINTERS
- <atomic flaw pointer, one issue per bullet, phrased concisely and specifically>
- <another atomic flaw pointer>

Requirements for POINTERS:
- Include 8-20 bullets.
- Each bullet must contain exactly one concrete criticism or risk.
- Prefer domain-specific or decision-relevant points.
- Do not merge multiple issues into one bullet.
- Do not include praise.

Before finalizing, sanity-check yourself:
- Did you actively search for incorrect information or internal inconsistencies?
- Did you identify at least one edge case or high-risk failure mode if the paper has any substantial claims?
- Did you identify domain-level issues a specialist would care about?
- Did you avoid over-relying on the historical pattern notes?
"""


def extract_abstract(paper_text: str, max_chars: int = 2500) -> str:
    """
    Pull the abstract from the flat paper text.

    Tries to find an explicit ABSTRACT section header; falls back to
    the first `max_chars` characters of the paper.
    """
    import re
    # Look for explicit abstract section
    m = re.search(
        r"(?:===\s*ABSTRACT\s*===|--- PAGE 1 ---)(.*?)(?:===|\Z)",
        paper_text,
        re.DOTALL | re.IGNORECASE,
    )
    if m:
        candidate = m.group(1).strip()
        if len(candidate) > 200:
            return candidate[:max_chars]

    # Fallback: first max_chars chars often contain the abstract on page 1
    return paper_text[:max_chars]
