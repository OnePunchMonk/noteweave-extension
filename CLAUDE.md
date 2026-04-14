## graphify

This project has a graphify knowledge graph at graphify-out/.

Rules:
- Before answering architecture or codebase questions, read graphify-out/GRAPH_REPORT.md for god nodes and community structure
- If graphify-out/wiki/index.md exists, navigate it instead of reading raw files
- After modifying code files in this session, run `python3 -c "from graphify.watch import _rebuild_code; from pathlib import Path; _rebuild_code(Path('.'))"` to keep the graph current

## Running Services

### Backend

**Local** (port 7432, hot-reload + RQ worker):
```bash
tmux new-session -d -s nw-backend-local 'cd backend && source .venv/bin/activate && python main.py --local'
```

**Prod** (port 7433 + RQ worker):
```bash
tmux new-session -d -s nw-backend-prod 'cd backend && source .venv/bin/activate && python main.py --prod'
```

> `main.py` automatically spawns RQ worker subprocesses. When the server stops, workers are terminated too.
> - **Local**: 1 uvicorn worker (hot-reload), 8 RQ workers
> - **Prod**: 4 uvicorn workers (async WS), 8 RQ workers
> - Same Redis config, same RQ workers, same behavior. Only difference: local has hot-reload (forces single uvicorn process).
> - Redis config (4GB, allkeys-lru, RDB every 15min) applied automatically on startup via `core/redis_setup.py`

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

### VS Code Extension (Publish)

1. Bump version in `frontend/extension/package.json`
2. Package & publish:
```bash
cd frontend/extension && vsce publish --pat "<PAT_TOKEN>"
```

> PAT is from Azure DevOps (dev.azure.com) → User Settings → Personal Access Tokens. Scope: **Marketplace > Manage**, Organization: **All accessible organizations**. Publisher: `noteweave`.

### Useful tmux commands
```bash
tmux list-sessions              # list all sessions
tmux attach -t <session-name>   # attach to a session
tmux kill-session -t <name>     # kill a session
# Ctrl+b d                      # detach from a session
```
