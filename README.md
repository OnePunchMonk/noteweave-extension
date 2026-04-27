# Noteweave

AI-powered research assistant — from hypothesis to paper, automated.

## Full System Architecture

![Full Architecture](docs/full-architecture.png)

The diagram above is the 30-second tour. Three frontends on the left feed into the FastAPI core; inside the core, the web process and RQ workers communicate **only through Redis** — they never call each other directly. Workers fan out to LLM providers, search providers, and Postgres. The bottom panel shows the actual WS message types that flow over the wire.

---

## Overview

Noteweave is a multi-agent research platform that automates the full research lifecycle: literature search, hypothesis generation, experiment execution, paper drafting, and peer review. It consists of three frontends (VS Code extension, web dashboard, CLI) backed by a FastAPI server with Redis-based session management and an RQ worker pool that runs agent pipelines.

```
User -> Dashboard / Extension / CLI -> Backend -> OpenAI / Anthropic / S2 / arXiv
        (Auth)        (nw_ext_*)       (FastAPI)   (LLM + search APIs)
```

## Frontend Architecture

![Frontend Architecture](docs/frontend-architecture.png)

The webapp **issues** `nw_ext_*` tokens; the extension **uses** them. They are otherwise completely independent apps — different stacks (Next.js vs raw VS Code Extension API), different transports (HTTP vs WebSocket), different state stores (localStorage vs `vscode.SecretStorage`). For deeper detail see [`frontend/extension/README.md`](frontend/extension/README.md) and [`frontend/webapp/README.md`](frontend/webapp/README.md).

## Backend ArchitecturShimming, smooshing, clauding, pondering, philosophising, churning, flibbergibilating, forging, determining, scheming, frolicking, mulling, susssing, coalescing, calculating, germinating, bakinge

![Backend Architecture](docs/backend-architecture.png)

Read the timeline left-to-right to follow the life of one user message — from WebSocket arrival through the worker's ReACT loop and back out as live events. The four reference panels under the timeline document the agent registry, mode/permission gates, Redis key shape, and Postgres tables. See [`backend/README.md`](backend/README.md) for the full layout.

---

## Project Structure

```
noteweave-extension/
├── backend/                 # FastAPI server + RQ worker
├── frontend/
│   ├── extension/           # VS Code extension (TypeScript + vanilla JS webview)
│   ├── webapp/              # Next.js dashboard (React 19 + Tailwind + shadcn/ui)
│   └── cli/                 # Terminal client (Python)
└── docs/                    # Architecture diagrams (.excalidraw + .png)
```

Each subdirectory has its own README with detailed documentation.

## Auth Flow

```
Webapp:     Email/Password or Google OAuth -> JWT stored in localStorage
Extension:  Paste nw_ext_* token (generated on webapp dashboard) -> stored in VS Code secrets
CLI:        noteweave login -> opens dashboard -> paste nw_ext_* -> stored in ~/.noteweave/token
```

## Stack

| Layer | Tech |
|-------|------|
| Backend | FastAPI + Uvicorn |
| Queue | Redis + RQ |
| Database | PostgreSQL (users, tokens, usage) |
| Frontend (Webapp) | Next.js 16 + React 19 + Tailwind + shadcn/ui |
| Frontend (Extension) | VS Code Extension API + vanilla JS webview |
| Frontend (CLI) | Python (click + websockets) |
| LLMs | OpenAI (gpt-5.4) + Anthropic (claude-sonnet-4-6) |
| Search | Semantic Scholar + arXiv + Tavily |
| Deploy | Railway (web + worker + Redis) |

## Quick Start

```bash
# Backend
cd backend && cp .env.example .env  # fill in API keys
source .venv/bin/activate && python main.py --local

# Webapp
cd frontend/webapp && ./start.sh --local

# Extension
cd frontend/extension && pnpm install && pnpm run compile
# Then F5 in VS Code to launch
```

## API Endpoints

| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/auth/signup` | — | Email+password signup |
| POST | `/auth/login` | — | Login, returns JWT |
| POST | `/auth/google` | — | Google OAuth code exchange |
| POST | `/auth/verify-token` | Bearer | Verify JWT or extension token |
| GET | `/users/me` | Bearer | User profile |
| PUT | `/users/me` | Bearer | Update profile |
| DELETE | `/users/me` | Bearer | Delete account |
| GET | `/users/me/usage` | Bearer | Token usage breakdown |
| POST | `/users/me/tokens` | Bearer | Generate extension token |
| GET | `/users/me/tokens` | Bearer | List extension tokens |
| DELETE | `/users/me/tokens/{id}` | Bearer | Revoke token |
| POST | `/chat` | Bearer | SSE streaming chat |
| POST | `/agents/*` | Bearer | Synchronous agent endpoints |
| WS | `/ws/{session_id}` | Query | Full ReACT pipeline |
| POST | `/bfts/llm` | Bearer | LLM proxy for BFTS |
| GET | `/health` | — | Health + Redis status |
