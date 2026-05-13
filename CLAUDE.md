## graphify

This project has a graphify knowledge graph at `graphify-out/`. **Use it before grep/find/raw file reads** for any "what/where/how does X work" question.

### Lookup order (always)
1. `graphify-out/wiki/index.md` — 10 god nodes + 43 community articles
2. `graphify-out/wiki/<GodNode>.md` — if the question names a god node (e.g. `ReACTAgent.md`, `Tool.md`, `SearchConfig.md`)
3. `graphify-out/wiki/Community_N.md` — for subsystem questions (routing, agents, providers, etc.)
4. `graphify query "<question>"` — BFS over graph.json for anything not covered by a wiki article
5. Raw file Read **only** if wiki + query don't give enough, or you need exact line-level detail

### Commands

```bash
# Query the graph (fast, index-only, no file reads)
backend/.venv/bin/graphify query "coding agent tool use" --budget 3000
backend/.venv/bin/graphify query "how does routing work" --budget 2000 --dfs

# Rebuild after editing code in this session (keeps graph + wiki current)
python3 -c "from graphify.watch import _rebuild_code; from pathlib import Path; _rebuild_code(Path('.'))"

# Save a notable Q&A back into the graph memory (feedback loop)
backend/.venv/bin/graphify save-result --question "..." --answer "..." --nodes CodingAgent ReACTAgent
```

> The `graphify` CLI lives in `backend/.venv/bin/graphify` (not on global PATH). `python3 -m graphify` won't work outside that venv.

### Trust levels
- `EXTRACTED` edges → AST-derived, trust them.
- `INFERRED` edges → LLM-guessed, verify before acting.

### When the graph is stale
If you just edited code, rebuild before answering structural questions — otherwise the wiki's method/edge list lags your changes.

## Running Services

### Backend

**Local** (port 7432, hot-reload, optional RQ workers):
```bash
# Default: no RQ workers (server only)
tmux new-session -d -s nw-backend-local 'cd backend && source .venv/bin/activate && python main.py --local'

# With local RQ workers (8 by default, listens on `noteweave_local` queue):
tmux new-session -d -s nw-backend-local 'cd backend && source .venv/bin/activate && NW_LOCAL_WORKERS=1 python main.py --local'
```

> Local workers subscribe to a separate queue (`noteweave_local`, set via `NW_QUEUE`) so they can never steal prod jobs. Useful for testing pipeline changes end-to-end without a prod restart.

**Prod** (port 7433 + RQ workers):
```bash
tmux new-session -d -s nw-backend-prod 'cd backend && source .venv/bin/activate && python main.py --prod'
```

### Restart procedure (local OR prod) — strict order

Never just `tmux kill-session` and restart — uvicorn + RQ workers can outlive the parent and keep the port held. Always:

1. **List** every process holding the port (`7432` for local, `7433` for prod). PID `841987` (or whatever the SSH tunnel PID is) is the prod tunnel — leave it alone.
   ```bash
   lsof -i:7433 -P -n   # or :7432 for local
   ss -tlnp | grep 7433
   pgrep -af "main.py --prod"   # or --local
   pgrep -af "rq worker"
   ```
2. **Kill each PID with SIGKILL (-9), not SIGTERM.** SIGTERM lets uvicorn workers hang on in-flight requests.
   ```bash
   kill -9 <pid1> <pid2> ...
   ```
   Then re-check the port is free:
   ```bash
   lsof -ti:7433 | grep -v <ssh_tunnel_pid> || echo "port clean"
   ```
3. **Then** restart in tmux with the command above.

> `main.py` automatically spawns RQ worker subprocesses in prod mode (always) and in local mode when `NW_LOCAL_WORKERS=1` is set. When the server stops, workers are *supposed* to terminate too — but if SIGTERM was used or the parent was killed uncleanly, RQ workers can become orphans. Always `pgrep -af "worker.py --worker-id"` after killing and SIGKILL any survivors before restart.
> - **Local (default)**: 1 uvicorn worker (hot-reload), **0 RQ workers**.
> - **Local with `NW_LOCAL_WORKERS=1`**: 1 uvicorn worker + 8 RQ workers. Workers listen on `noteweave_local` queue (NEVER `noteweave` — that's prod's). Same `backend/logs/worker-{i}.log` files as prod, so if you're tailing those, sessions in the user's local extension can land on either pool depending on which is running.
> - **Prod**: 4 uvicorn workers (async WS), 8 RQ workers, queue `noteweave`.
> - Redis config (4GB, allkeys-lru, RDB every 15min) applied automatically on startup via `core/redis_setup.py`.

### arXiv Index Sync (ES + Qdrant for hybrid fusion)

Keeps the local Elasticsearch + Qdrant indices used by `fusion_search`'s
hybrid mode (gemini grounded + native arXiv RRF) up to date. Pulls new
papers from arXiv via OAI-PMH (`~/arxiv_harvest/harvest.py`) since the
last cursor, then ingests them into ES (BM25) and Qdrant (MiniLM vectors).

Containers expected at `localhost:9200` (ES) and `localhost:6333` (Qdrant).
Script auto-starts the docker containers if they're stopped.

**Manual run:**
```bash
cd backend && ./scripts/sync_arxiv_index.sh
```

**Scheduled (recommended — weekly via tmux loop):**
```bash
tmux new-session -d -s nw-arxiv-sync -c /home/yashwardhan/code/sanyam-noteweave-extension/backend \
  'while true; do bash scripts/sync_arxiv_index.sh; sleep 604800; done'
```

604800s = 7 days. Logs land in `backend/logs/arxiv_sync.log`. Each cycle
takes ~5-30min depending on how many new papers arXiv emitted that week.
The Qdrant embedding step is GPU-accelerated when CUDA is available
(falls back to CPU otherwise).

### S2 Enrichment (citation_count + venue for arxiv index)

Backfills `venue` + `citation_count` fields on the local ES `arxiv_papers`
index using Semantic Scholar's `/paper/batch` endpoint. Without this, the
arxiv index has no citation or venue data — only what came from the
OAI-PMH harvest (mostly empty `journal_ref`). With this, `venue="NeurIPS"`
queries hit the local cache instead of needing a live S2 call per request.

Rate-limited to 1 req/s with `S2_API_KEY` (set in `backend/.env`). Each
cycle processes ~3000 papers per hour. Full corpus (~3M) converges over
~6 weeks of continuous running, then maintains steady state.

**Manual run:**
```bash
backend/.venv/bin/python backend/scripts/s2_enrich_arxiv.py --max 3000
```

**Scheduled (recommended — every 4 hours via tmux loop):**
```bash
tmux new-session -d -s nw-s2-enrich -c /home/yashwardhan/code/sanyam-noteweave-extension \
  'while true; do backend/.venv/bin/python backend/scripts/s2_enrich_arxiv.py --max 3000; sleep 14400; done'
```

`--max 3000` caps each cycle so it always finishes within the 14400s
(4h) window. Logs go to stdout (visible via `tmux attach -t nw-s2-enrich`).

### Frontend Webapp

**Local** (port 3000, API -> localhost:7432):
```bash
tmux new-session -d -s nw-webapp-local 'export NVM_DIR="$HOME/.nvm" && . "$NVM_DIR/nvm.sh" && nvm use 20 && cd frontend/webapp && ./start.sh --local'
```

**Prod** (port 3001, API -> https://api.noteweave.io):
```bash
tmux new-session -d -s nw-webapp-prod 'export NVM_DIR="$HOME/.nvm" && . "$NVM_DIR/nvm.sh" && nvm use 20 && cd frontend/webapp && NEXT_PUBLIC_API_URL=https://api.noteweave.io ./start.sh --prod'
```

> **Note:** `.env.local` overrides `.env.production` in Next.js. For prod builds, always pass `NEXT_PUBLIC_API_URL=https://api.noteweave.io` explicitly to avoid the webapp calling localhost.

### Marketing Site (`frontend/main_webapp`)

Static HTML/CSS/JS. Local serves the working tree live; prod serves a snapshot in `dist-prod/` that is refreshed only when the prod tmux is (re)started — so source edits do NOT reach the live site until you restart prod.

**Local** (port 3006, live working tree):
```bash
tmux new-session -d -s nw-main-webapp-local 'export NVM_DIR="$HOME/.nvm" && . "$NVM_DIR/nvm.sh" && nvm use 20 && cd frontend/main_webapp && ./start.sh --local'
```

**Prod** (port 3005, nginx-linked, serves `dist-prod/` snapshot):
```bash
tmux new-session -d -s nw-main-webapp-prod 'export NVM_DIR="$HOME/.nvm" && . "$NVM_DIR/nvm.sh" && nvm use 20 && cd frontend/main_webapp && ./start.sh --prod'
```

> Workflow: edit files → see them on `:3006` → when happy, kill `nw-main-webapp-prod` and restart it (the `--prod` startup rsyncs source → `dist-prod/` before serving). The old single `nw-main-webapp` tmux is obsolete.

### VS Code Extension (Publish)

1. Bump version in `frontend/extension/package.json`
2. Package & publish:
```bash
cd frontend/extension && vsce publish --pat "<PAT_TOKEN>"
```

> PAT is from Azure DevOps (dev.azure.com) → User Settings → Personal Access Tokens. Scope: **Marketplace > Manage**, Organization: **All accessible organizations**. Publisher: `noteweave`.

### LLM Observability — Portkey Gateway + local index

Every OpenAI client constructed in the backend routes through Portkey's
gateway (`https://api.portkey.ai/v1`). Prompts, completions, tool calls,
tokens, latency, and cost surface in the Portkey dashboard at
[app.portkey.ai](https://app.portkey.ai). Anthropic + Gemini still go
direct (stage-2 work).

**How traces group:**
- `x-portkey-trace-id` = noteweave chat `session_id` (from `/ws/{session_id}`)
- `x-portkey-metadata` = `{_user: <user_id>, agent: <name>, iteration: <n>, noteweave_session_id: <id>}`
- One chat = one Portkey trace; all LLM calls in that chat group as spans.

**Local index** (`noteweave_observability.llm_calls`): every OpenAI call
gets one row with `trace_id`, `openai_request_id`, `user_id`, `session_id`,
`agent_name`, `iteration`, `status`, `duration_ms`, and `portkey_url`
(deep-link into the Portkey dashboard filtered by trace_id). Query:
```sql
SELECT trace_id, agent_name, iteration, status, duration_ms, portkey_url
FROM noteweave_observability.llm_calls
ORDER BY id DESC LIMIT 20;
```

**Required `.env`:**
- `PORTKEY_API_KEY` — Portkey API key
- `PORTKEY_ORG_ID` — Portkey org UUID (for building dashboard URLs)

**Disable per-provider:** set `PORTKEY_ROUTE_OPENAI=0` to bypass and hit
OpenAI directly. Killing `PORTKEY_API_KEY` disables routing entirely.

Implementation: [backend/core/portkey.py](backend/core/portkey.py) (gateway
+ httpx event-hook auto-logger), [backend/core/portkey_context.py](backend/core/portkey_context.py)
(ContextVar trace state), [backend/core/llm_call_log.py](backend/core/llm_call_log.py)
(async write queue to Postgres).

### Useful tmux commands
```bash
tmux list-sessions              # list all sessions
tmux attach -t <session-name>   # attach to a session
tmux kill-session -t <name>     # kill a session
# Ctrl+b d                      # detach from a session
```
