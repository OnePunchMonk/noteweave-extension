# NoteWeave Extension

AI research agent inside VSCode — hypothesis → experiments → paper draft, powered by Claude and GPT.

**Pipeline:** Orchestrator → Planner → Hypothesis → Coding → Draft → Reviewer

---

## Architecture

```
VSCode Extension (frontend/)          FastAPI Backend (backend/)
─────────────────────────────         ──────────────────────────
Webview UI (main.js)                  LangGraph pipeline
AgentClient.ts  ←──WebSocket──►  routes/websocket.py
FileSystemBridge.ts                   agents/ (6 nodes)
  writes files to workspace           utils/llm_utils.py
  runs python locally                   → OpenAI  gpt-5.4-nano
  sends exec_result back                → Anthropic claude-sonnet-4-6
```

---

## Prerequisites

- Python 3.11+
- Node.js 18+ and pnpm (`npm install -g pnpm`)
- VSCode 1.85+
- API keys: Anthropic, OpenAI, Semantic Scholar (optional), Tavily

---

## Backend

### 1. Install dependencies

```bash
cd backend
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -e .
```

Or with `uv` (faster):
```bash
cd backend
uv sync
source .venv/bin/activate
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env and fill in your API keys:
#   ANTHROPIC_API_KEY=sk-ant-...
#   OPENAI_API_KEY=sk-...
#   S2_API_KEY=...         (Semantic Scholar — optional but recommended)
#   TAVILY_API_KEY=tvly-... (required for dataset search)
```

### 3. Start the server

```bash
python main.py
# → Uvicorn running on http://0.0.0.0:7432
```

Verify:
```bash
curl http://localhost:7432/health
# {"status":"ok","sessions":0}
```

---

## Frontend (VSCode Extension)

### 1. Install dependencies

```bash
cd frontend
pnpm install
```

### 2. Compile TypeScript

```bash
pnpm run compile
```

### 3. Launch in Extension Development Host

Open `frontend/` as a workspace in VSCode, then press **F5**.

A new Extension Development Host window opens with NoteWeave loaded.

In that window:
1. `File → Open Folder` — open the folder where experiment files will be written
2. Click the NoteWeave icon in the Activity Bar (or right-click → Move to Secondary Side Bar)
3. Click ⚙ to configure API keys (use platform keys or BYOK)
4. Start chatting

---

## BYOK (Bring Your Own Keys)

Users can provide their own API keys directly in the sidebar:

1. Click ⚙ in the NoteWeave header
2. Select **"Use my own keys"**
3. Enter Anthropic, OpenAI, and/or S2 keys
4. Click Save — keys are stored in VSCode's encrypted SecretStorage (OS keychain)

Keys are sent to the backend over WebSocket on connect and stored per-session — never logged, never persisted server-side.

---

## Agent Pipeline

| Agent | Role |
|---|---|
| **Orchestrator** | Greets user, answers questions, confirms research intent, writes `conversation_summary.md` |
| **Planner** | Reads summary, asks targeted follow-up questions, finalizes research spec |
| **Hypothesis** | Searches Semantic Scholar, generates idea + `instructions.md` |
| **Coding** | Picks dataset (HuggingFace/Kaggle), generates & runs Python experiments via WebSocket |
| **Draft** | Writes paper section by section in LaTeX |
| **Reviewer** | NeurIPS rubric review — user can approve or trigger another cycle |

---

## Models

| Usage | Model |
|---|---|
| General (planning, hypothesis, draft, review) | `gpt-5.4-nano` |
| Code generation (experiment scripts) | `claude-sonnet-4-6` |

---

## Project Structure

```
noteweave-extension/
├── backend/
│   ├── agents/          # LangGraph nodes
│   ├── core/            # Config, session state
│   ├── prompts/         # All LLM prompts
│   ├── routes/          # FastAPI WebSocket + health
│   ├── schemas/         # Pydantic models
│   ├── services/        # GraphRunner
│   ├── utils/           # LLM utils, dataset utils
│   ├── noteweave/       # Copied core logic (S2 tool, ideation, writeup)
│   ├── main.py
│   ├── graph.py
│   ├── pyproject.toml
│   └── .env.example
└── frontend/
    ├── src/
    │   ├── extension.ts
    │   ├── SidebarProvider.ts
    │   ├── AgentClient.ts
    │   └── FileSystemBridge.ts
    ├── media/
    │   ├── main.js
    │   ├── style.css
    │   └── icon.svg
    └── package.json
```
