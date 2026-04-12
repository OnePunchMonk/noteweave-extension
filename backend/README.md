# NoteWeave Backend

FastAPI server with Redis-backed sessions and RQ worker for running multi-agent research pipelines.

## Architecture

![Backend Architecture](../docs/backend-architecture.png)

## Overview

The backend consists of two processes that communicate via Redis:

1. **FastAPI Web Process** — handles HTTP/WebSocket connections, auth, message routing
2. **RQ Worker Process** — runs agent pipelines (orchestrator -> specialists -> LLM APIs)

`main.py` automatically spawns both processes. When the server stops, the worker is terminated too.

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

| Agent | LLM | Max Iterations | Purpose |
|-------|-----|----------------|---------|
| Orchestrator | OpenAI gpt-5.4-nano | 25 | Routes between specialists |
| Planner | OpenAI gpt-5.4-nano | 15 | Builds ResearchBrief interactively |
| Hypothesis | OpenAI gpt-5.4-nano | 6 | Runs search pipeline, copies results to client |
| Coding | Anthropic claude-sonnet-4-6 | 60 | Generates and runs experiments on client |
| Draft | OpenAI gpt-5.4-nano | 50 | Sectional LaTeX paper writing |
| Reviewer | OpenAI gpt-5.4-nano | 8 | E3 critic review, approve/cycle decision |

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
