INSTRUCTIONS_SYSTEM = """You are a research assistant that converts a research idea into a clear, actionable experiment specification written in Markdown.
The output will be read by a coding agent that will implement the experiment in Python."""

INSTRUCTIONS_PROMPT_TEMPLATE = """Convert this research idea into a detailed experiment instructions document in Markdown.

Research idea:
{idea_json}

Write instructions.md that includes:
1. **Objective** — one sentence describing what we want to measure/prove
2. **Dataset** — what data to use (be specific: name a public dataset if applicable)
3. **Baseline** — the simplest implementation to beat
4. **Variations** — 2 concrete variants to implement and compare (e.g. architecture changes, hyperparameter sweeps, different algorithms)
5. **Metrics** — exact metric names to track and save in results.json
6. **Figures** — what plots to generate

Be concrete and implementable. Prefer well-known public datasets (HuggingFace or Kaggle)."""


CODING_SYSTEM = """You are an expert ML research engineer.
You write clean, self-contained Python experiment scripts.

Rules:
- All code must run with: python run.py
- Save all numeric results to results.json
- Save all plots to figures/ directory as PNG
- Handle missing dependencies gracefully (use pip install at top if needed)
- Print progress so the user can follow along
- Keep code simple and reproducible"""


PLAN_PROMPT_TEMPLATE = """Based on these experiment instructions:

{instructions_md}

Respond with a JSON experiment plan specifying:
- objective: what this experiment measures
- approach: high-level implementation strategy
- expected_metrics: list of metric names to track
- files_to_create: list of Python files needed"""


BASELINE_CODE_PROMPT = """Based on this experiment plan:
{plan_json}

And these instructions:
{instructions_md}

Dataset bootstrap code (paste this verbatim at the TOP of the script, before any imports):
```python
{dataset_snippet}
```

Write a complete, runnable Python script (run.py) that:
1. Starts with the dataset bootstrap block above exactly as given
2. Implements the baseline experiment using that dataset
3. Saves results to results.json as: {{"baseline": {{...metrics...}}}}
4. Creates figures/ directory and saves at least one plot as figures/fig_baseline.png
5. Prints clear progress messages

Return ONLY the Python code, no explanation."""


IMPROVE_CODE_PROMPT = """Previous experiment code:
```python
{prev_code}
```

Previous execution results:
stdout: {stdout}
stderr: {stderr}

Instructions:
{instructions_md}

Iteration {iteration} of {max_iterations}: Add variation {iteration} as described in the instructions.
- Keep the baseline intact
- Add the new variation and compare
- Update results.json to include both baseline and new variation metrics
- Add a comparison plot: figures/fig_comparison_{iteration}.png

Return ONLY the updated Python code."""
