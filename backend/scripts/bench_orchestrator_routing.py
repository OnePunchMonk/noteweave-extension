"""
bench_orchestrator_routing.py — Measure routing accuracy of the orchestrator
across gpt-5 family models on fresh research asks (Case A).

Goal: for each prompt, run N=10 LLM calls per model and count how often the
orchestrator picks `agent="scoping"` (correct, per the HARD RULE in
ORCHESTRATOR_STATIC when scope_brief is empty) vs `agent="exploration"`
(wrong) vs `chat` / `finish` / other.

We construct the orchestrator's system prompt + task block exactly as
pipeline.py + orchestrator.run() would — same `Current pipeline state:`
block, same tools schema — and call the model directly. No Redis sessions,
no pipeline mutation.

Run with:
    NW_QUEUE=noteweave_local backend/.venv/bin/python backend/scripts/bench_orchestrator_routing.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

# Make the backend importable
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import openai  # noqa: E402

from services.agents.prompts.base import ORCHESTRATOR_STATIC  # noqa: E402
from services.agents.prompts.utils import ORCHESTRATOR_STATE_RECENCY_NOTE  # noqa: E402
from services.tools.routing import route_to_agent_tool  # noqa: E402

MODELS = ["gpt-5-nano", "gpt-5-mini", "gpt-5.4", "gpt-5.5"]
RUNS_PER_PROMPT = 10
PROMPTS = [
    # All Case A: fresh research ask, no paper link, scope_brief empty.
    # Correct route = scoping.
    "Find me Wav2Lip or similar SOTA implementations that could be used for Synclabs",
    "I want to benchmark retrieval-augmented generation on long-context documents",
    "Help me research diffusion models for protein folding",
    "Find recent papers on speculative decoding for LLM inference",
    "I'm exploring chain-of-thought distillation for small language models",
]


def build_state_block(state: dict) -> str:
    """Mirror orchestrator.run() lines 178+ — emit DECISION_KEYS always."""
    DECISION_KEYS = ("scope_brief", "papers", "found_papers", "analyses", "instructions_md")
    seen: set[str] = set()
    lines: list[str] = []
    for k, v in state.items():
        if k in ("paper_records", "review_raw") or k.startswith("_"):
            continue
        seen.add(k)
        lines.append(f"- {k}: {'SET' if v else 'empty'}")
    for k in DECISION_KEYS:
        if k not in seen:
            lines.append(f"- {k}: empty")
    return "\n".join(lines)


def build_task(user_message: str) -> str:
    # Empty state: brand-new session. scope_brief empty.
    state = {
        "requirements": "",
        "idea": "",
        "instructions_md": "",
        "papers": "",
        "experiment_results": "",
        "plots": "",
        "draft": "",
        "review": "",
        "cycle_count": "",
        "model_overrides": {"orchestrator": "gpt-5.4"},  # SET (truthy)
        "original_problem": user_message,  # SET (truthy)
    }
    state_summary = build_state_block(state)
    return (
        f"User message: {user_message}\n\n"
        f"Current pipeline state:\n{state_summary}\n\n"
        f"{ORCHESTRATOR_STATE_RECENCY_NOTE}"
    )


def build_tools_schema() -> list[dict]:
    """Same shape base._openai_tools() emits — wrap each Tool in OpenAI format."""
    from services.tools.common import chat_tool
    from services.tools.filesystem import finish_tool

    rt = route_to_agent_tool()
    ch = chat_tool("orchestrator")
    fi = finish_tool()
    out = []
    for t in (rt, ch, fi):
        out.append({
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        })
    return out


def classify_choice(tool_calls) -> str:
    """Return one of: scoping | exploration | chat | finish | invalid | none."""
    if not tool_calls:
        return "none"
    for tc in tool_calls:
        name = tc.function.name
        if name == "route_to_agent":
            try:
                args = json.loads(tc.function.arguments or "{}")
            except Exception:
                return "invalid"
            agent = (args.get("agent") or "").strip().lower()
            if agent in ("scoping", "exploration"):
                return agent
            return "invalid"
        if name == "chat":
            return "chat"
        if name == "finish":
            return "finish"
    return "none"


async def call_once(client, model: str, system_prompt: str, task: str, tools: list[dict]):
    """Single non-streaming call. Returns (choice, latency_ms, output_tokens)."""
    t0 = time.monotonic()
    kwargs = dict(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task},
        ],
        tools=tools,
        tool_choice="auto",
    )
    # gpt-5 family uses reasoning by default; we keep it as-is (no
    # reasoning_effort override — 5.4/5.5 reject it with tools anyway,
    # and the others default to medium which matches production behavior).
    try:
        resp = await client.chat.completions.create(**kwargs)
        latency_ms = int((time.monotonic() - t0) * 1000)
        msg = resp.choices[0].message
        choice = classify_choice(msg.tool_calls)
        out_tokens = resp.usage.completion_tokens if resp.usage else -1
        return choice, latency_ms, out_tokens, None
    except Exception as e:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return "error", latency_ms, 0, type(e).__name__ + ": " + str(e)[:200]


async def bench():
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        # Try loading from backend/.env
        env_path = ROOT / ".env"
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                if line.startswith("OPENAI_API_KEY="):
                    api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not api_key:
        print("OPENAI_API_KEY not set", file=sys.stderr)
        sys.exit(1)

    client = openai.AsyncOpenAI(api_key=api_key)

    system_prompt = ORCHESTRATOR_STATIC
    tools = build_tools_schema()

    print(f"Tools schema route_to_agent.agent.enum = "
          f"{tools[0]['function']['parameters']['properties']['agent']['enum']}")
    print(f"Models: {MODELS}")
    print(f"Prompts: {len(PROMPTS)} × {RUNS_PER_PROMPT} runs each = "
          f"{len(PROMPTS) * RUNS_PER_PROMPT} calls per model "
          f"= {len(MODELS) * len(PROMPTS) * RUNS_PER_PROMPT} total\n")

    # Results[model][prompt_idx] = Counter of choices
    results: dict[str, list[Counter]] = {
        m: [Counter() for _ in PROMPTS] for m in MODELS
    }
    latencies: dict[str, list[int]] = defaultdict(list)
    errors: dict[str, list[str]] = defaultdict(list)

    for model in MODELS:
        print(f"=== {model} ===")
        for pi, prompt in enumerate(PROMPTS):
            task = build_task(prompt)
            # Fire all N runs for this (model, prompt) concurrently.
            coros = [
                call_once(client, model, system_prompt, task, tools)
                for _ in range(RUNS_PER_PROMPT)
            ]
            outcomes = await asyncio.gather(*coros)
            for choice, latency_ms, _, err in outcomes:
                results[model][pi][choice] += 1
                latencies[model].append(latency_ms)
                if err:
                    errors[model].append(err)
            row = results[model][pi]
            print(f"  [{pi+1}/{len(PROMPTS)}] {prompt[:60]:<60} "
                  f"scoping={row['scoping']:>2} exploration={row['exploration']:>2} "
                  f"chat={row['chat']:>2} finish={row['finish']:>2} "
                  f"err={row['error']:>2} other={row['none']+row['invalid']:>2}")
        print()

    # Aggregate
    print("\n" + "=" * 78)
    print("SUMMARY — Case A: fresh research ask, scope_brief empty")
    print(f"Correct route = scoping. Wrong = exploration / chat / finish / error.")
    print("=" * 78)
    print(f"{'model':<14} {'scoping':>8} {'expl':>6} {'chat':>5} {'fin':>4} "
          f"{'err':>4} {'oth':>4}  {'accuracy':>9}  {'p50_ms':>7}  {'p95_ms':>7}")
    print("-" * 78)
    for model in MODELS:
        tot = Counter()
        for row in results[model]:
            tot.update(row)
        total_calls = sum(tot.values())
        accuracy = (tot["scoping"] / total_calls) if total_calls else 0
        lat = sorted(latencies[model])
        p50 = lat[len(lat) // 2] if lat else 0
        p95 = lat[int(len(lat) * 0.95)] if lat else 0
        print(f"{model:<14} {tot['scoping']:>8} {tot['exploration']:>6} "
              f"{tot['chat']:>5} {tot['finish']:>4} {tot['error']:>4} "
              f"{tot['none']+tot['invalid']:>4}  {accuracy:>8.0%}  "
              f"{p50:>7} {p95:>7}")
    print()
    if any(errors.values()):
        print("\nErrors encountered:")
        for m, errs in errors.items():
            if errs:
                print(f"  {m}: {len(errs)} errors")
                for e in errs[:3]:
                    print(f"    - {e}")


if __name__ == "__main__":
    asyncio.run(bench())
