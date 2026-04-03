# NoteWeave

AI-powered research assistant — from hypothesis to paper, automated.

```
User → CLI / VS Code Extension → Backend Server → OpenAI / Anthropic / S2 / arXiv
         (thin client)            (all logic)       (LLM + search APIs)
```

## Architecture

```
noteweave-extension/
├── backend/                    # FastAPI server (deploy on server)
│   ├── agents/                 # ReACT agents
│   ├── resxiv/                 # Paper search + deep analysis + recommendation
│   ├── treesearch/             # BFTS coding agent (Best-First Tree Search)
│   ├── prompts/                # Cacheable static prompts per agent
│   ├── core/                   # Auth, config, session
│   ├── routes/                 # HTTP + WebSocket endpoints
│   └── .env                    # API keys (not committed)
│
├── frontend/
│   ├── cli/                    # Terminal client (Python + Rich)
│   │   └── treesearch/         # Bundled BFTS (runs on user's machine)
│   └── extension/              # VS Code extension (TypeScript)
│       └── treesearch/         # Bundled BFTS (runs on user's machine)
```

## Pipeline

```
Orchestrator
  → Planner       — gathers requirements, builds ResearchBrief
  → Hypothesis    — resxiv: search S2+arXiv → rerank → download → E3 deep analysis → plan
  → Coding        — BFTS: 4-stage tree search (implement → tune → research → ablate)
  → Draft         — writes paper section by section (LaTeX)
  → Reviewer      — E3 two-pass critic, approve or cycle
```

Each agent is a **ReACT loop** (Thought → Action → Observation) with per-agent tool permissions.

---

## Quick Start

### 1. Backend

```bash
cd backend

# Create venv and install deps
uv venv .venv --python 3.12
source .venv/bin/activate
uv pip install fastapi uvicorn pydantic pydantic-settings PyJWT requests websockets openai anthropic pyyaml numpy tiktoken tenacity aiohttp pandas markdown arxiv

# For SPECTER2 reranker + E3 critic (optional, needs PyTorch + GPU)
uv pip install torch --index-url https://download.pytorch.org/whl/cu130
uv pip install sentence-transformers

# Set API keys
cp .env.example .env
# Edit .env with your keys

# Start server
python main.py
```

### 2. CLI

```bash
cd frontend
source ../backend/.venv/bin/activate
uv pip install rich requests websockets
python -m cli --server http://localhost:7432
```

### 3. VS Code Extension

```bash
cd frontend/extension
npm install && npx tsc
# Press F5 in VS Code to launch Extension Development Host
```

Set `noteweave.serverUrl` in VS Code Settings to `ws://localhost:7432`.

---

## Testing

### Backend (curl)

```bash
# Health
curl http://localhost:7432/health

# Signup + Login
curl -X POST http://localhost:7432/auth/signup \
  -H "Content-Type: application/json" \
  -d '{"email":"test@test.com","password":"test123"}'

TOKEN=$(curl -s -X POST http://localhost:7432/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"test@test.com","password":"test123"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])")

# Chat (SSE)
curl -N -X POST http://localhost:7432/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"What is attention in transformers?"}'

# WebSocket (needs wscat)
wscat -c "ws://localhost:7432/ws/test?token=$TOKEN"
```

### CLI

```bash
python -m cli --server http://localhost:7432
# /help, /files, @pipeline <topic>, @hypothesis <topic>, ! ls, /quit
```

### Extension

Press F5 → Login → Type message → Watch agent terminal.

---

## Agent Tool Permissions

| Agent | bash | write | read | list | grep | ask_user | Specific |
|-------|------|-------|------|------|------|----------|----------|
| Orchestrator | - | - | - | - | - | Yes | route_to_agent |
| Planner | - | - | Yes | Yes | Yes | Yes | finalize_brief |
| Hypothesis | - | - | Yes | Yes | Yes | - | run_full_pipeline, run_e3_critic |
| Coding | **Yes** | **Yes** | Yes | Yes | Yes | - | prepare_bfts, run_bfts |
| Draft | - | - | Yes | Yes | Yes | - | write_section |
| Reviewer | - | - | Yes | Yes | Yes | Yes | review_with_e3 |

---

## Environment Variables (.env)

```
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
S2_API_KEY=...
TAVILY_API_KEY=tvly-...
JWT_SECRET=<32+ chars>
```
