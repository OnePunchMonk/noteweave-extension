# dspy_experiment

Exploratory sandbox for using [DSPy](https://dspy.ai) to optimize NoteWeave's
LLM components.

## Why this folder exists

Every prompt in the backend is now centralized under
[services/agents/prompts/](../services/agents/prompts/) and indexed in
[registry.py](../services/agents/prompts/registry.py) (70 entries). That registry
is the bridge: DSPy enumerates prompts, runs them with structured signatures,
measures outcomes, and proposes optimized variants — all without touching the
call sites that import the originals.

This folder is **exploratory**, not production. It uses the backend `.venv`
(dspy was installed alongside backend deps) but the code here is not imported
by `main.py`.

## Optimization targets (in priority order)

1. **Agent prompts** — system prompts for ReACT agents (orchestrator, scoping,
   exploration, coding, draft, reviewer). These are the largest, most
   leveraged prompts in the system.
2. **Tool calls** — when an agent decides which tool to call and how to fill
   its args. Failures here are silent and compound across long runs.
3. **Context management** — what gets included in / compacted out of an
   agent's working context. Affects both quality and token cost.
4. **Long-horizon tasks** — multi-stage execution (scoping → exploration →
   coding → execution → draft). End-to-end optimization vs per-stage local
   optimization.

## Layout

```
dspy_experiment/
├── README.md           ← this file
├── ROADMAP.md          ← detailed plan per target
├── .gitignore
├── registry_bridge.py  ← load PROMPTS dict + helpers to wrap entries as dspy.Signature
├── hello.py            ← smallest possible end-to-end DSPy run (sanity check)
└── runs/               ← per-experiment outputs (gitignored)
```

## Running

Activate the backend venv:

```bash
source ../.venv/bin/activate
```

Then run any script:

```bash
python hello.py
```

Set `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY` / `GEMINI_API_KEY`) in the env
or in `backend/.env` — `registry_bridge.load_env()` picks them up.

## DSPy version

Installed `dspy 3.2.1` via `uv pip install dspy` against `backend/.venv`.
Side effect: downgraded `openai` 2.31→2.24, `jsonschema` 4.26→4.23,
`typer` 0.24→0.23. None broke prod imports — verified post-restart.
