## graphify

This project has a graphify knowledge graph at graphify-out/.

Rules:
- Before answering architecture or codebase questions, read graphify-out/GRAPH_REPORT.md for god nodes and community structure
- If graphify-out/wiki/index.md exists, navigate it instead of reading raw files
- After modifying code files in this session, run `python3 -c "from graphify.watch import _rebuild_code; from pathlib import Path; _rebuild_code(Path('.'))"` to keep the graph current

## Running Services

### Backend

**Local** (port 7432, hot-reload, NO RQ workers):
```bash
tmux new-session -d -s nw-backend-local 'cd backend && source .venv/bin/activate && python main.py --local'
```

**Prod** (port 7433 + RQ workers):
```bash
tmux new-session -d -s nw-backend-prod 'cd backend && source .venv/bin/activate && python main.py --prod'
```

> `main.py` automatically spawns RQ worker subprocesses in prod mode. When the server stops, workers are terminated too.
> - **Local**: 1 uvicorn worker (hot-reload), **0 RQ workers** (local shared the `noteweave` queue with prod and stole jobs with stale env — prod is the only worker pool now).
> - **Prod**: 4 uvicorn workers (async WS), 8 RQ workers.
> - Redis config (4GB, allkeys-lru, RDB every 15min) applied automatically on startup via `core/redis_setup.py`.

### Papers Crawler (bioRxiv + medRxiv)

Incrementally ingests new preprints into `papers.biorxiv` / `papers.medrxiv` (same `noteweave` DB, `papers` schema). Reads cursor from `papers.crawl_state`.

**Manual run:**
```bash
cd backend && ./scripts/crawl_papers.sh
```

**Scheduled (recommended — every 6 hours via tmux loop):**
```bash
tmux new-session -d -s nw-crawler -c /home/yashwardhan/code/sanyam-noteweave-extension/backend \
  'source .venv/bin/activate && while true; do python -m services.search.fusion.crawler; sleep 21600; done'
```

Or as an RQ job (one-shot or via scheduler):
```python
from redis import Redis; from rq import Queue; from core.config import get_settings
q = Queue("noteweave", connection=Redis.from_url(get_settings().redis_url))
q.enqueue("jobs.papers_crawl_job.run_papers_crawl", job_timeout=3600)
```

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
