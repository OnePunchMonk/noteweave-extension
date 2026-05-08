# DSPy Optimization Roadmap

## What DSPy gives us

DSPy treats a prompt as a *program* — a `Signature` declaring typed inputs and
outputs, executed by a `Module` (e.g. `dspy.Predict`, `dspy.ChainOfThought`,
`dspy.ReAct`). An *optimizer* (e.g. `BootstrapFewShot`, `MIPROv2`,
`COPRO`) then rewrites the prompt to maximize a metric over a labeled dev set.

The interesting unlock for us: **the optimizer can rewrite the system prompt
itself**, not just the few-shot examples. So if our hand-tuned
`ORCHESTRATOR_STATIC` block is suboptimal, MIPROv2 can find a better one
empirically — provided we can score outputs.

## Targets

### 1. Agent prompts (start here)

Each ReACT agent has a static system block in
[`services/agents/prompts/base.py`](../services/agents/prompts/base.py):
`ORCHESTRATOR_STATIC`, `SCOPING_STATIC`, `EXPLORATION_STATIC`,
`CODING_STATIC`, `DRAFT_STATIC`, `REVIEWER_STATIC`.

**The hard part is the metric.** For each agent, what counts as a good run?

| Agent | Candidate metric |
|---|---|
| Scoping | Did the brief capture the user's actual intent? (LLM-judge against held-out user clarifications) |
| Exploration | Did the planner produce hypotheses the user found useful? (thumbs-up rate, or downstream coding success) |
| Coding | Did the experiment script run end-to-end without intervention? (binary, easy to log) |
| Reviewer | Does the review match human reviewer scores? (correlation on labeled papers) |

**Easiest first**: coding agent — binary "did the script run" is automatic.
Hardest: scoping/exploration — needs human judgment.

### 2. Tool calls

Every agent decides at each step: which tool, what args. Failures look like:
- Calling `arxiv_search` when `semantic_scholar` would surface the right paper
- Filling a `path` arg with a relative path the workspace can't resolve
- Looping on the same tool with marginally different args

DSPy's `dspy.ReAct` module is purpose-built for this — it learns the
tool-selection policy from traces. We'd need to log production traces (already
have these in `runs/<session_id>/`) and define correctness for tool calls.

**Specific question worth answering first**: are most production failures
*prompt* problems or *tool-arg* problems? If the latter, optimizing the
system prompt won't help — we need to optimize the tool-call schema and
pre-validation.

### 3. Context management

Every agent has a compaction threshold and a strategy for what to keep
vs summarize. Currently a hand-tuned heuristic in
[`utils/compaction.py`](../utils/compaction.py).

DSPy angle: treat compaction as a learned function — input = full transcript,
output = compacted version, metric = does the next agent step still succeed
with the compacted context vs the full one?

### 4. Long-horizon tasks

The hardest target. End-to-end: user query → final paper draft. DSPy can
optimize multi-step pipelines (`dspy.ChainOfThought` composition), but the
reward signal is sparse (one final outcome per ~30 minutes of compute).

**Realistic approach**: don't optimize end-to-end directly. Optimize each
stage with a stage-local metric, then verify end-to-end behavior didn't
regress on a held-out set.

## Practical sequencing

1. **Bridge** — `registry_bridge.py` wraps every entry in `PROMPTS` as a
   `dspy.Signature`. (Pure mechanical: input fields = `{}` placeholders,
   output field = "response".)
2. **Hello-world** — load one prompt, run it through DSPy with
   `dspy.LM("openai/gpt-4o-mini")`, check the output matches what the
   non-DSPy call site produces. (No optimization yet.)
3. **First eval set** — pick coding-agent "did script run" as the metric.
   Need ~20 labeled examples (script + expected pass/fail).
4. **First optimization** — `BootstrapFewShot` on `CODING_STATIC` against
   the eval set. Compare to baseline. If optimizer wins, register the
   optimized text as a new entry in `PROMPTS` (e.g.
   `agents.base.coding_static.optimized_v1`) and A/B in prod via env flag.
5. **Iterate** to other agents, then tool calls, then compaction.

## Open questions

- Does DSPy's `dspy.LM` work cleanly with the litellm-via-Vertex setup the
  backend uses for Gemini? (May need a custom client adapter.)
- How do we keep the optimization runs cheap? Each `MIPROv2` run can hit
  the LM 1000+ times. Use `gpt-4o-mini` for proposals, keep the production
  model for evaluation only.
- Where do labels come from for non-trivial metrics? Need either user
  feedback (slow) or LLM-judge (fast but noisy and biased toward the judge's
  preferences).
