# NoteWeave

AI-powered research assistant — from hypothesis to paper, automated.

```
User → CLI / VS Code Extension → Backend Server → OpenAI / Anthropic / S2 / arXiv
         (thin client)            (all logic)       (LLM + search APIs)
```

---

## File Tree

```
noteweave-extension/
│
├── backend/                              # FastAPI server — ALL business logic
│   ├── main.py                           # Entry point (uvicorn)
│   ├── __main__.py                       # python -m backend
│   ├── .env.example                      # API keys template
│   │
│   ├── agents/                           # ReACT agent framework
│   │   ├── base.py                       # ReACT loop, tool registry, per-agent permissions
│   │   ├── orchestrator.py               # Routes between agents, runs continuation
│   │   ├── planner.py                    # Builds 10-point ResearchBrief from user input
│   │   ├── hypothesis.py                 # Runs resxiv full pipeline (search → E3 analysis)
│   │   ├── coding.py                     # BFTS tree search, venv setup, code execution
│   │   ├── draft.py                      # Writes paper sections (LaTeX)
│   │   ├── reviewer.py                   # E3 two-pass critic review
│   │   └── tools_e3.py                   # Shared E3 critic (used by hypothesis + reviewer)
│   │
│   ├── core/
│   │   ├── config.py                     # Settings from .env (pydantic-settings)
│   │   ├── auth.py                       # JWT auth, signup/login, user store
│   │   ├── session.py                    # WebSocket session + message routing
│   │   └── workspace.py                  # Workspace scanner + context memory
│   │
│   ├── routes/
│   │   ├── health.py                     # GET /health
│   │   ├── auth.py                       # POST /auth/signup, /auth/login
│   │   ├── chat.py                       # POST /chat (SSE streaming)
│   │   ├── agents.py                     # POST /agents/* (one-shot agent calls)
│   │   ├── websocket.py                  # WS /ws/{session_id} (full ReACT pipeline)
│   │   └── _deps.py                      # Auth dependency (Bearer token)
│   │
│   ├── prompts/
│   │   ├── base.py                       # Static cacheable prompts (per agent)
│   │   ├── coding.py, draft.py, ...      # Legacy prompt templates
│   │
│   ├── services/
│   │   └── pipeline.py                   # Wires agents, handles DIRECT vs orchestrator routing
│   │
│   ├── utils/
│   │   ├── llm_utils.py                  # OpenAI + Anthropic async LLM helpers
│   │   ├── tools.py                      # Agent tool execution utilities
│   │   └── dataset_utils.py              # Dataset discovery helpers
│   │
│   ├── resxiv/                           # Full resxiv research engine
│   │   ├── search/                       # S2 + arXiv search, SPECTER2 reranking, paper selection
│   │   │   ├── orchestrator.py           # End-to-end: search → rerank → download → analyze → recommend
│   │   │   ├── pipeline.py               # Lightweight search-only pipeline
│   │   │   ├── s2_client.py              # Semantic Scholar API (rate-limited, retry with backoff)
│   │   │   ├── arxiv_client.py           # arXiv API client
│   │   │   ├── tiered_reranker.py        # Stage 1: SPECTER2, Stage 2: LLM reranking
│   │   │   ├── paper_selector.py         # LLM picks 1-7 complementary papers
│   │   │   ├── download_manager.py       # PDF download + cache
│   │   │   ├── analysis_runner.py        # Runs E3 critic on downloaded PDFs
│   │   │   ├── models.py                 # ResearchBrief, Paper, QuerySession
│   │   │   └── config.py                 # SearchConfig, FilterConfig, etc.
│   │   ├── deep_analysis/                # E3 enhanced two-pass critic (13-section review)
│   │   ├── recommender/                  # Trust ranking + experimental plan generation
│   │   ├── continuation/                 # Agentic iteration engine (ADVANCE, RETRY, PIVOT, etc.)
│   │   └── core/                         # LLMProvider, RunStorage, AppConfig
│   │
│   ├── treesearch/                       # BFTS coding agent (from AI Scientist)
│   │   ├── agent_manager.py              # 4-stage orchestration
│   │   ├── parallel_agent.py             # Best-first tree search + node selection
│   │   ├── interpreter.py                # Code execution sandbox
│   │   ├── journal.py                    # Node tree data structure
│   │   ├── launch_scientist_bfts.py      # BFTS entry point
│   │   └── bfts_config.yaml              # Default config
│   │
│   ├── research/                         # Ideation + extractor helpers
│   │   ├── perform_ideation_temp_free.py # Idea generation loop
│   │   ├── extractor/                    # PDF OCR + LLM analysis
│   │   └── tools/semantic_scholar.py     # S2 search tool
│   │
│   └── schemas/                          # Pydantic request/response models
│
├── frontend/
│   ├── cli/                              # Terminal client (Python + Rich)
│   │   ├── main.py                       # REPL entry point, / commands, @ routing
│   │   ├── client.py                     # HTTP (chat SSE) + WS (pipeline) client
│   │   ├── auth.py                       # /login, /logout, token storage (~/.noteweave/token)
│   │   ├── executor.py                   # Local code exec (tmux or subprocess)
│   │   ├── terminal.py                   # tmux session for live terminal
│   │   ├── context.py                    # Local file reading, workspace scan
│   │   └── treesearch/                   # Bundled BFTS (for local execution)
│   │
│   └── extension/                        # VS Code extension (TypeScript)
│       ├── src/
│       │   ├── extension.ts              # Activation, command registration
│       │   ├── SidebarProvider.ts         # Webview provider, auth, terminal integration
│       │   ├── AgentClient.ts            # HTTP + WS client, tool call handling
│       │   └── FileSystemBridge.ts       # Local file ops (read, write, list, grep, run)
│       ├── media/
│       │   ├── main.js                   # Webview UI logic (message rendering, @ picker)
│       │   └── style.css                 # UI styles (vertical steps, tool blocks)
│       ├── treesearch/                   # Bundled BFTS (for local execution)
│       ├── package.json                  # VS Code extension manifest
│       └── tsconfig.json
│
├── .gitignore
└── README.md
```

---

## How the Backend Works

The backend is a **FastAPI server** that holds ALL business logic, API keys, and agent code.

### Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/health` | No | Health check |
| POST | `/auth/signup` | No | Create account → returns JWT |
| POST | `/auth/login` | No | Login → returns JWT |
| POST | `/chat` | Bearer | SSE streaming chat (simple Q&A) |
| POST | `/agents/hypothesis` | Bearer | One-shot hypothesis (search + idea) |
| POST | `/agents/coding` | Bearer | One-shot code generation |
| POST | `/agents/draft` | Bearer | One-shot paper draft |
| POST | `/agents/review` | Bearer | One-shot review |
| WS | `/ws/{session_id}?token=...` | Query | Full ReACT agent pipeline |

### Agent Pipeline (over WebSocket)

```
Client connects to WS → sends message → Orchestrator starts

Orchestrator (ReACT loop):
  Thought: User wants to research X. Need requirements first.
  Action: route_to_agent("planner")

  Planner (ReACT loop):
    Action: list_files(".")           → client lists workspace
    Action: read_file("session.md")   → client reads file
    Action: ask_user("What dataset?") → client shows question, user answers
    Action: finalize_brief({...})     → saves .noteweave/context_planner.md
    Final Answer: {brief}

  Orchestrator:
    Action: route_to_agent("hypothesis")

  Hypothesis (ReACT loop):
    Action: run_full_pipeline({brief})  → resxiv: search → rerank → download → E3 → plan
    Final Answer: {papers, plan}        → saves .noteweave/context_hypothesis.md

  Orchestrator:
    Action: route_to_agent("coding")

  Coding (ReACT loop):
    Action: ask_user("pip, uv, or conda?")   → user picks
    Action: bash("uv venv experiment/venv")   → runs in client terminal
    Action: bash("uv pip install torch ...")   → runs in client terminal
    Action: prepare_bfts({idea})               → creates config files
    Action: run_bfts({experiment_dir})          → BFTS runs on client (10-30 min)
    Action: read_file("results.json")          → reads results
    Final Answer: {results}                    → saves .noteweave/context_coding.md

  Orchestrator:
    Action: route_to_agent("draft")

  Draft (ReACT loop):
    Action: read_file("results.json")
    Action: write_section("Abstract", "...")
    Action: write_section("Introduction", "...")
    ...
    Final Answer: {draft}                      → saves .noteweave/context_draft.md

  Orchestrator:
    Action: route_to_agent("reviewer")

  Reviewer (ReACT loop):
    Action: review_with_e3(draft)              → E3 13-section critique
    Action: ask_user("Score 6/10. Approve or revise?")
    Final Answer: {decision: "approve"}        → saves .noteweave/context_review.md

  Orchestrator:
    Final Answer: pipeline complete
    → {type: "done"}
```

### WS Message Protocol

```
Client → Server:
  {type: "workspace_path", path: "/home/user/project", workspace_summary: "..."}
  {type: "message", text: "Research efficient attention"}
  {type: "observation", tool: "bash", result: "{stdout, stderr, exit_code}"}
  {type: "observation", tool: "read_file", result: "file content..."}
  {type: "observation", tool: "write_file", result: "{success: true}"}
  {type: "observation", tool: "list_files", result: "file1\nfile2/\nfile3"}
  {type: "approval", decision: "approve"|"cycle"}

Server → Client:
  {type: "agent_switch", agent: "planner", description: "Starting planner..."}
  {type: "thought", agent: "planner", text: "Thought: Need dataset...\nAction: ask_user"}
  {type: "action", agent: "planner", tool: "ask_user", args: {question: "What dataset?"}}
  {type: "action", agent: "coding", tool: "bash", args: {command: "pip install torch"}}
  {type: "action", agent: "coding", tool: "write_file", args: {path: "run.py", content: "..."}}
  {type: "stream", agent: "hypothesis", text: "Searching S2 + arXiv..."}
  {type: "draft_section", section_key: "abstract", section_title: "Abstract", content: "..."}
  {type: "done", message: "Complete."}
  {type: "error", message: "..."}
```

---

## How the CLI Works

The CLI is a **thin Python terminal client** using Rich for rendering.

### Startup Flow
1. `python -m cli --server http://localhost:7432`
2. Prompts for workspace path (or uses saved path from `~/.noteweave/workspace`)
3. Checks for login token (`~/.noteweave/token`) — prompts login if missing
4. Initializes tmux terminal session (if available)
5. Scans workspace for prior `.noteweave/context_*.md` files → shows checkpoint status
6. Drops into REPL

### Message Routing
- **Regular text** → `@pipeline` via WS (orchestrator decides)
- **`@hypothesis <topic>`** → `[DIRECT:hypothesis]` via WS (skip orchestrator)
- **`@coding`** → `[DIRECT:coding]` via WS
- **`@file.py message`** → reads file, prepends as context, sends via WS

### Tool Execution
When the server sends `{type: "action", tool: "bash", args: {command: "..."}}`:
1. CLI runs command locally via tmux (user watches live) or subprocess
2. Captures stdout/stderr/exit_code
3. Sends back `{type: "observation", tool: "bash", result: "..."}`

### Commands

| Category | Command | Description |
|----------|---------|-------------|
| **Chat** | `message` | Chat with AI (via orchestrator WS) |
| | `@file.py msg` | Attach file as context |
| **Pipeline** | `@pipeline <topic>` | Full pipeline (orchestrator) |
| | `@hypothesis <topic>` | Direct to hypothesis agent |
| | `@coding` | Direct to coding agent |
| | `@draft` | Direct to draft agent |
| | `@review` | Direct to reviewer agent |
| **Files** | `/files [glob]` | List workspace files |
| | `/read <path>` | Display file with syntax highlighting |
| | `/add <path>` | Attach file to context |
| | `/context` | Show attached files |
| | `/clear` | Clear context + history |
| **Shell** | `/bash <cmd>` | Run shell command in workspace |
| | `! <cmd>` | Shorthand for /bash |
| **Workspace** | `/workspace` | Show current path |
| | `/workspace set <path>` | Change workspace |
| | `/workspace create <name>` | Create in ~/noteweave_workspaces/ |
| **System** | `/login` | Sign in |
| | `/logout` | Sign out |
| | `/status` | Server health |
| | `/help` | Show all commands |
| | `/quit` | Exit |

---

## How the Extension Works

The extension is a **VS Code sidebar webview** that provides the same functionality as the CLI.

### Components

| File | Role |
|------|------|
| `extension.ts` | Registers sidebar view + commands |
| `SidebarProvider.ts` | Creates webview, handles auth, creates terminal, routes messages |
| `AgentClient.ts` | HTTP (chat/health) + WS (pipeline) client, handles tool calls |
| `FileSystemBridge.ts` | Local file ops: read, write, list, grep, run commands |
| `main.js` | Webview UI: message rendering, @ file picker, agent selector |
| `style.css` | Styles: vertical step blocks, thought/action rendering |

### Flow
1. Extension activates → sidebar loads webview
2. Webview sends `{type: "ready"}` → SidebarProvider checks for auth token
3. If no token → prompts login (VS Code input boxes) → stores in SecretStorage
4. Creates `AgentClient` with auth token + terminal callback
5. User types message → routes based on agent selector:
   - "auto" → WS pipeline (orchestrator decides)
   - specific agent → WS with `[DIRECT:agent]` prefix
6. Server sends actions → AgentClient handles:
   - `ask_user` → shows question in webview, user answers
   - `bash`/`run_code` → opens **"🔬 NoteWeave Agent" terminal**, runs command live
   - `write_file`/`read_file`/`list_files`/`grep_file` → FileSystemBridge
7. Results sent back as observations → agent continues

### Terminal Integration
- Commands from the coding agent run in a dedicated VS Code terminal
- Terminal has `🔬 NoteWeave` prompt to show it's agent-controlled
- Output captured via temp file → sent back to LLM as observation
- User can watch commands execute in real time

### UI Rendering
- **Thoughts** → italic dimmed text (hidden when action is `ask_user`)
- **Tool calls** → collapsible blocks (click to expand args)
- **ask_user** → prominent question block with rose border
- **Stream text** → inline rendering
- **Agent switch** → header badge updates (● planner, ● coding, etc.)

---

## Agent Tool Permissions

| Agent | bash | write | read | list | grep | ask_user | Specific tools |
|-------|------|-------|------|------|------|----------|---------------|
| **Orchestrator** | - | - | - | - | - | Yes | route_to_agent, run_continuation, chat |
| **Planner** | - | - | Yes | Yes | Yes | Yes | finalize_brief |
| **Hypothesis** | - | - | Yes | Yes | Yes | - | run_full_pipeline, run_e3_critic |
| **Coding** | **Yes** | **Yes** | Yes | Yes | Yes | **Yes** | prepare_bfts, run_bfts |
| **Draft** | - | - | Yes | Yes | Yes | - | write_section |
| **Reviewer** | - | - | Yes | Yes | Yes | Yes | review_with_e3 |

Only the **coding agent** can install packages, create venvs, and run shell commands.

---

## Workspace Context

Each workspace has a `.noteweave/` directory with persistent context:

```
workspace/.noteweave/
├── context_planner.md       # Research Plan (topic, dataset, metric, hardware)
├── context_hypothesis.md    # Papers found, relevance scores, summaries
├── context_coding.md        # BFTS results, metrics, code paths
├── context_draft.md         # Draft sections written
├── context_review.md        # E3 review feedback, decision
└── session_*.md             # Session logs (timestamped)
```

Agents auto-load prior context on startup — resume where you left off.

---

## Quick Start

### 1. Backend

```bash
cd backend
uv venv .venv --python 3.12
source .venv/bin/activate
uv pip install fastapi uvicorn pydantic pydantic-settings PyJWT requests websockets \
  openai anthropic pyyaml numpy tiktoken tenacity aiohttp pandas markdown arxiv

# GPU support (optional)
uv pip install torch --index-url https://download.pytorch.org/whl/cu130
uv pip install sentence-transformers

cp .env.example .env   # Fill in API keys
python main.py          # Starts on http://0.0.0.0:7432
```

### 2. CLI

```bash
cd frontend
source ../backend/.venv/bin/activate
uv pip install rich requests websockets
python -m cli --server http://localhost:7432
```

### 3. Extension

```bash
cd frontend/extension
npm install && npx tsc
# Press F5 in VS Code → Extension Development Host
```

---

## Environment Variables (.env)

```
OPENAI_API_KEY=sk-...           # Required — all LLM calls
ANTHROPIC_API_KEY=sk-ant-...    # Required — coding agent
S2_API_KEY=...                  # Semantic Scholar (get from semanticscholar.org/product/api)
TAVILY_API_KEY=tvly-...         # Optional — dataset search
JWT_SECRET=<32+ chars>          # Auth token signing
```
