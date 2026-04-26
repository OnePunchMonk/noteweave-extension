# Noteweave Backend

FastAPI server with Redis-backed sessions and RQ worker for running multi-agent research pipelines.

## Architecture

![Backend Architecture](../docs/backend-architecture.png)

The diagram traces the life of one WebSocket message from arrival through worker pickup to publish. Read the timeline left-to-right; the reference panels below document the agent registry, the three permission modes (auto/ask/plan), the Redis key shape, and the Postgres tables.

## Overview

The backend consists of two processes that communicate via Redis:

1. **FastAPI Web Process** — handles HTTP/WebSocket connections, auth, message routing
2. **RQ Worker Process** (×8 in prod) — runs agent pipelines (orchestrator → specialists → LLM APIs)

`main.py` spawns the RQ workers as subprocesses in `--prod`. In `--local` no workers are spawned by default — set `NW_LOCAL_WORKERS=1` to enable. Local and prod use **separate queue names** (`noteweave_local` vs `noteweave`) so a local worker can never claim a prod job.

## Directory Structure

```
backend/
├── main.py                  # Entry point (uvicorn + auto-spawns RQ worker)
├── worker.py                # RQ worker entry point
├── core/
│   ├── config.py            # Settings from .env (pydantic-settings)
│   ├── auth.py              # JWT creation/verification + extension token auth
│   ├── database.py          # asyncpg PostgreSQL connection pool
│   ├── redis_client.py      # Async + sync Redis pools
│   ├── session.py           # RedisSession (worker) + WebSocketBridge (web)
│   ├── session_store.py     # SyncSessionStore + AsyncSessionStore (Redis key management)
│   └── workspace.py         # Workspace scanner + context memory
├── routes/
│   ├── auth.py              # /auth/* — signup, login, google OAuth, verify-token
│   ├── users.py             # /users/* — profile, tokens, usage, plan
│   ├── websocket.py         # /ws/{session_id} — full pipeline WS endpoint
│   ├── chat.py              # /chat — SSE streaming (OpenAI)
│   ├── agents.py            # /agents/* — synchronous agent REST endpoints
│   ├── bfts.py              # /bfts/llm — LLM proxy for BFTS runner
│   └── health.py            # /health — Redis ping + queue count
├── services/
│   ├── pipeline.py          # Agent orchestration (routes to specialists)
│   ├── agents/              # ReACT agents + system prompts
│   │   ├── base.py          # ReACT loop, tool registry, LLM integration
│   │   ├── orchestrator.py  # Routes between agents based on session state
│   │   ├── planner.py       # Builds ResearchBrief interactively
│   │   ├── hypothesis.py    # Paper search + E3 analysis
│   │   ├── coding.py        # Experiment code generation (Claude)
│   │   ├── draft.py         # Sectional LaTeX paper writing
│   │   ├── reviewer.py      # E3 two-pass critic review
│   │   └── prompts/         # Agent system prompts
│   ├── tools/               # Reusable tool definitions
│   ├── search/              # Paper search pipeline (resxiv)
│   ├── deep_analysis/       # E3 enhanced two-pass critic
│   ├── recommender/         # Experimental plan generation
│   └── llm/                 # LLM provider abstraction
├── jobs/
│   └── pipeline_job.py      # RQ job entry point (sync wrapper)
├── migrations/              # PostgreSQL schema migrations
├── Dockerfile               # Web service container
├── Dockerfile.worker        # Worker service container
└── docker-compose.yml       # Local dev (web + worker + Redis)
```

## Data Flow

```
Extension --WebSocket--> FastAPI Web Process
                            |
                            v
                     Redis (pub/sub + queues + state)
                            |
                            v
                     RQ Worker Process
                            |
                            v
                     Agent Pipeline
                     (Orchestrator -> Planner -> Hypothesis -> Coding -> Draft -> Reviewer)
                            |
                            v
                     LLM APIs (OpenAI, Anthropic) + Search APIs (S2, arXiv, Tavily)
```

## Session Management (Redis)

All session state lives in Redis with 24h TTL. No chat history is persisted to PostgreSQL.

| Redis Key | Purpose |
|-----------|---------|
| `session:{sid}:state` | User info, workspace path |
| `session:{sid}:runtime` | Current agent, status, pending input |
| `session:{sid}:pipeline_state` | Research brief, papers, experiment results, draft |
| `session:{sid}:msg_buffer` | Event replay buffer (capped at 5000) |
| `session:{sid}:obs_queue` | Client-side tool observations (BRPOP) |
| `session:{sid}:answer_queue` | User answers to ask_user prompts (BRPOP) |
| `session:{sid}:active` | Pipeline running flag |
| `session:{sid}:job_id` | Active RQ job ID |
| `channel:session:{sid}` | Pub/sub channel for live events |

## PostgreSQL Tables

| Table | Purpose |
|-------|---------|
| `users` | User accounts (email, plan, tokens_used/limit, auth_provider) |
| `ext_tokens` | Extension auth tokens (SHA-256 hash, FK -> users) |
| `token_usage` | Per-agent/model token consumption tracking |

## Agent Pipeline

Agents live under `services/agents/`. The orchestrator runs by default; users can also pin a specific agent via the `target_agent` field on `userMessage` (the extension's slash menu).

| Agent | Module | Default Provider | Purpose |
|-------|--------|------------------|---------|
| Orchestrator | `orchestrator.py` | OpenAI | Routes among specialists; never touches tools directly |
| Scoping | `scoping.py` | OpenAI | Asks clarifying questions, builds the research brief |
| Exploration | `exploration.py` | OpenAI | Paper search + analysis (S2, arXiv, bioRxiv, medRxiv) |
| Execution | `execution.py` | Anthropic | LangGraph experiment runner with artifact verification |
| Smart Coding | `smart_coding.py` | Anthropic | Plan → generate code → approval → run experiment |
| Coding | `coding.py` | Anthropic | Pure code generation in the agent loop |
| Draft | `draft.py` | OpenAI | Sectional LaTeX paper writing |
| Debug Loop | `debug_loop.py` | Anthropic | Interactive failure repair |

All agents inherit the ReACT base in `services/agents/base.py` (streaming, plan-mode forcing, ask-mode permission gating, in-place compaction). Per-agent model overrides come from the extension's settings panel via `model_overrides` on the WebSocket message — pick a Claude model for an OpenAI-default agent and the loop transparently routes through the Anthropic path.

### Modes (auto / ask / plan)

| Mode | Behavior |
|------|----------|
| `auto`  | Tools run without prompting (default) |
| `ask`   | Each non-trivial tool call requires user approval — `permission_request` → `wait_permission_decision` |
| `plan`  | First turn must call `plan(...)` before any side-effecting tool |

Tools that are *always* allowed even in ask mode: `ask_user`, `chat`, `finish`, `plan`, `plan_update`, `route_to_agent`, `read_memory`, `write_memory`, `finalize_brief`, `run_continuation`.

### Mid-run interjection

The client can send `{type: "message", interject: true}` while a pipeline is running. Instead of starting a fresh job, the message is pushed onto `answer_queue:{sid}` and picked up by the active agent's interjection listener. Useful for steering long-running runs without losing context.

## Running

```bash
# Local (port 7432, hot-reload + RQ worker)
source .venv/bin/activate && python main.py --local

# Production (port 7433 + RQ worker)
source .venv/bin/activate && python main.py --prod

# Docker
docker compose up
```

## Environment Variables

Copy `.env.example` to `.env` and fill in:

- `DATABASE_URL` — PostgreSQL connection string
- `REDIS_URL` — Redis connection string
- `OPENAI_API_KEY` — OpenAI API key
- `ANTHROPIC_API_KEY` — Anthropic API key
- `S2_API_KEY` — Semantic Scholar API key
- `TAVILY_API_KEY` — Tavily API key
- `JWT_SECRET` — Secret for signing JWTs
- `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` — Google OAuth credentials
