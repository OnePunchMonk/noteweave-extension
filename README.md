# NoteWeave

AI-powered research assistant — from hypothesis to paper, automated.

```
User → Dashboard / Extension / CLI → Backend → OpenAI / Anthropic / S2 / arXiv
        (Clerk auth)   (nw_ext_*)    (FastAPI)   (LLM + search APIs)
```

---

## Architecture

```
noteweave-extension/
│
├── backend/                              # FastAPI server — all business logic
│   ├── main.py                           # Entry point (uvicorn)
│   ├── core/                             # Infrastructure
│   │   ├── config.py                     # Settings from .env (pydantic-settings)
│   │   ├── auth.py                       # Clerk JWT verification + extension tokens
│   │   ├── database.py                   # Async Supabase client (users, tokens, usage)
│   │   ├── redis_client.py               # Async + sync Redis pools
│   │   ├── session.py                    # Redis-backed WS sessions (RedisSession + WebSocketBridge)
│   │   └── workspace.py                  # Workspace scanner + context memory
│   │
│   ├── schemas/                          # All Pydantic models
│   │
│   ├── routes/                           # Thin HTTP/WS handlers
│   │   ├── auth.py                       # POST /auth/verify-token, /auth/webhook/clerk
│   │   ├── users.py                      # GET/PUT/DELETE /users/me, /users/me/usage, /tokens, /plan
│   │   ├── health.py                     # GET /health (Redis status)
│   │   ├── websocket.py                  # WS /ws/{sid} (RQ job enqueue + Redis relay)
│   │   ├── chat.py                       # POST /chat (SSE streaming)
│   │   ├── agents.py                     # POST /agents/{hypothesis,coding,draft,review}
│   │   └── bfts.py                       # POST /bfts/llm (LLM proxy for BFTS)
│   │
│   ├── services/                         # ALL business logic
│   │   ├── pipeline.py                   # Agent orchestration
│   │   ├── agents/                       # ReACT agents + prompts
│   │   │   ├── base.py                   # ReACT loop, tool registry
│   │   │   ├── types.py                  # Tool + AgentResult dataclasses
│   │   │   ├── orchestrator.py           # Routes between agents
│   │   │   ├── planner.py               # Builds ResearchBrief
│   │   │   ├── hypothesis.py            # Paper search + E3 analysis
│   │   │   ├── coding.py               # Experiment code generation
│   │   │   ├── draft.py                # LaTeX paper writing
│   │   │   ├── reviewer.py             # E3 two-pass critic review
│   │   │   └── prompts/                # Agent system prompts
│   │   │
│   │   ├── tools/                       # Reusable tool definitions
│   │   │   ├── common.py               # ask_user, chat
│   │   │   ├── filesystem.py           # list_files, read, write, bash, grep
│   │   │   ├── search.py              # run_full_pipeline (paper search)
│   │   │   ├── analysis.py            # E3 critic tools
│   │   │   ├── datasets.py            # Tavily dataset search
│   │   │   ├── dataset_utils.py       # HF/Kaggle download helpers
│   │   │   ├── web.py                 # Tavily web search
│   │   │   ├── brief.py              # ResearchBrief finalization
│   │   │   ├── draft_tools.py        # write_section, assemble_and_compile
│   │   │   └── routing.py            # route_to_agent, run_continuation
│   │   │
│   │   ├── search/                    # Paper search pipeline
│   │   ├── deep_analysis/            # E3 enhanced two-pass critic
│   │   ├── recommender/              # Experimental plan generation
│   │   ├── llm/                      # LLM provider abstraction
│   │   ├── experiments/              # Analysis experiments
│   │   └── ideation/                 # Idea generation + S2 tools
│   │
│   ├── jobs/                          # RQ job definitions
│   │   └── pipeline_job.py           # Sync wrapper for RQ workers
│   ├── utils/                         # LLM helpers
│   ├── migrations/                    # Supabase SQL
│   ├── worker.py                      # RQ worker entry point
│   ├── Dockerfile                     # Web service
│   ├── Dockerfile.worker              # Worker service
│   ├── docker-compose.yml             # Local dev (web + worker + redis)
│   └── railway.json                   # Railway deployment config
│
├── frontend/
│   ├── webapp/                        # Next.js dashboard (Clerk auth)
│   │   ├── src/app/
│   │   │   ├── page.tsx              # Landing (Sign in / Sign up)
│   │   │   ├── login/page.tsx        # Clerk <SignIn/>
│   │   │   ├── signup/page.tsx       # Clerk <SignUp/> → onboarding
│   │   │   ├── onboarding/page.tsx   # Organization/school input
│   │   │   └── dashboard/page.tsx    # Profile, usage, plan, extension tokens
│   │   ├── src/components/           # shadcn/ui cards
│   │   └── src/lib/api.ts           # Backend API client
│   │
│   ├── extension/                    # VS Code extension
│   │   └── src/
│   │       ├── SidebarProvider.ts    # Auth (paste nw_ext_* token)
│   │       └── AgentClient.ts       # WS client with auto-reconnect
│   │
│   └── cli/                          # Terminal client
│       └── auth.py                   # Token-based login (paste nw_ext_*)
│
└── noteweave-bfts/                   # Standalone BFTS pip package
```

## Auth Flow

```
Dashboard:  Clerk <SignIn/> → Google / Email → Clerk JWT → backend verifies → syncs to Supabase
Extension:  Paste nw_ext_* token (from dashboard) → backend verifies → pipeline access
CLI:        noteweave login → opens dashboard → paste nw_ext_* → stored in ~/.noteweave/token
```

## API Endpoints

| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/auth/verify-token` | Bearer | Verify Clerk JWT or extension token |
| POST | `/auth/webhook/clerk` | Svix | Clerk webhook (user sync) |
| GET | `/users/me` | Bearer | User profile |
| PUT | `/users/me` | Bearer | Update profile (name, org) |
| DELETE | `/users/me` | Bearer | Delete account |
| GET | `/users/me/usage` | Bearer | Token usage + breakdown |
| GET | `/users/me/quota` | Bearer | Quota check |
| POST | `/users/me/plan` | Bearer | Change plan |
| POST | `/users/me/tokens` | Bearer | Generate extension token |
| GET | `/users/me/tokens` | Bearer | List extension tokens |
| DELETE | `/users/me/tokens/{id}` | Bearer | Revoke token |
| WS | `/ws/{session_id}` | Query | Full ReACT pipeline |
| GET | `/health` | — | Health + Redis status |

## Stack

| Layer | Tech |
|-------|------|
| Auth | Clerk (frontend SDK + backend verification) |
| Database | Supabase (PostgreSQL) |
| Cache/Queue | Redis Cloud + RQ |
| Backend | FastAPI + uvicorn |
| Frontend | Next.js + shadcn/ui + Tailwind |
| Extension | VS Code Extension API |
| LLMs | OpenAI (gpt-5.4-nano) + Anthropic (claude-sonnet-4-6) |
| Search | Semantic Scholar + arXiv + Tavily |
| Deploy | Railway (web + worker + Redis) |

## Setup

```bash
# Backend
cd backend
cp .env.example .env        # fill in API keys
docker compose up            # or: python main.py

# Dashboard
cd frontend/webapp
cp .env.local.example .env.local  # fill in Clerk keys
pnpm dev

# Extension
cd frontend/extension
pnpm install && pnpm run compile
# Then F5 in VS Code to launch
```
