"""
main.py — Noteweave backend server.

All business logic, API keys, agents, and LLM calls live here.
CLI and extension are thin clients that talk to this server.

Start with:
  python main.py --local   # port 7432, 1 uvicorn worker, hot-reload (dev) — NO RQ workers
  python main.py --prod    # port 7433, 4 uvicorn workers, 8 RQ workers

Local mode runs no RQ workers on purpose: local + prod share one Redis queue,
so a local worker could claim a job enqueued by prod (using local-mode .env,
keys, paths, etc.). Develop routes/websockets locally; test pipelines in prod.
"""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager

import secrets

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from core.config import apply_env, get_settings, MODE_PORTS
from core.logger import configure_logging
from core.redis_setup import configure_redis
from routes.health import router as health_router
from routes.auth import router as auth_router
from routes.chat import router as chat_router
from routes.agents import router as agents_router
from routes.websocket import router as ws_router
from routes.bfts import router as bfts_router
from routes.users import router as users_router
from routes.transcribe import router as transcribe_router
from routes.research import router as research_router
from routes.contact import router as contact_router
from routes.byok import router as byok_router
from routes.org_verification import router as org_verification_router
from routes.extension_meta import router as extension_meta_router
from routes.cli_meta import router as cli_meta_router
from routes.teams import router as teams_router
from routes.billing import router as billing_router
from routes.workspaces import router as workspaces_router
from routes.assets import router as assets_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    apply_env()
    configure_logging()
    # Initialize the DB pool on startup
    from core.database import get_pool, close_pool
    await get_pool()
    yield
    await close_pool()


app = FastAPI(
    title="Noteweave Backend",
    description="Research pipeline server — handles auth, LLM calls, agents, and search.",
    version="0.3.0",
    lifespan=lifespan,
)

# ── Basic Auth gate for browser access (docs, openapi.json, root) ────────────
# API endpoints work normally via headers — this only blocks browser snooping.

BROWSER_PATHS = {"/", "/docs", "/redoc", "/openapi.json"}


@app.middleware("http")
async def basic_auth_for_browser(request: Request, call_next):
    s = get_settings()
    # Only gate browser paths, and only if credentials are configured
    if s.docs_user and request.url.path in BROWSER_PATHS:
        import base64
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Basic "):
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Noteweave API"'},
                content="Unauthorized",
            )
        try:
            decoded = base64.b64decode(auth.split(" ", 1)[1]).decode()
            user, pwd = decoded.split(":", 1)
            if not (secrets.compare_digest(user, s.docs_user)
                    and secrets.compare_digest(pwd, s.docs_pass)):
                raise ValueError()
        except Exception:
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Noteweave API"'},
                content="Invalid credentials",
            )
    return await call_next(request)


# Locked-down CORS. We previously used ["*"], which lets any browser origin
# call the API with a stolen Authorization header. The webapp + extension are
# the only legitimate browser callers; the extension uses vscode-webview://
# scheme which we match by regex. Non-browser clients (CLI, RQ workers,
# server-to-server) don't go through CORS.
_ALLOWED_ORIGINS = [
    "https://noteweave.io",
    "https://www.noteweave.io",
    "https://apps.noteweave.io",
    "https://api.noteweave.io",
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:3005",
    "http://localhost:3006",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:3005",
    "http://127.0.0.1:3006",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_origin_regex=r"^vscode-webview://.*$",
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(agents_router)
app.include_router(ws_router)
app.include_router(bfts_router)
app.include_router(users_router)
app.include_router(transcribe_router)
app.include_router(research_router)
app.include_router(contact_router)
app.include_router(byok_router)
app.include_router(org_verification_router)
app.include_router(extension_meta_router)
app.include_router(cli_meta_router)
app.include_router(teams_router)
app.include_router(billing_router)
app.include_router(workspaces_router)
app.include_router(assets_router)


# ── Worker management ────────────────────────────────────────────────────────

def _start_rq_workers(count: int = 1, *, queue_name: str = "noteweave"):
    """Spawn RQ worker subprocesses. Returns list of Popen objects.

    queue_name: the RQ queue the workers subscribe to. Prod uses
    "noteweave"; local (when NW_LOCAL_WORKERS=1) uses "noteweave_local"
    so it can't accidentally claim prod jobs.
    """
    import subprocess, sys, os
    env = os.environ.copy()
    env["NW_QUEUE"] = queue_name
    cwd = os.path.dirname(os.path.abspath(__file__))
    procs = []
    log_dir = os.path.join(cwd, "logs")
    os.makedirs(log_dir, exist_ok=True)
    for i in range(count):
        log_file = open(os.path.join(log_dir, f"worker-{i}.log"), "a")
        p = subprocess.Popen(
            [sys.executable, "worker.py", f"--worker-id={i}"],
            cwd=cwd,
            env=env,
            stdout=log_file,
            stderr=log_file,
        )
        procs.append(p)
    return procs


def _stop_workers(procs):
    """Terminate all worker subprocesses."""
    import signal
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    for p in procs:
        try:
            p.wait(timeout=10)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Noteweave Backend Server")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--local", action="store_const", const="local", dest="mode",
                       help="Run in local mode (port 7432)")
    group.add_argument("--prod", action="store_const", const="prod", dest="mode",
                       help="Run in prod mode (port 7433)")
    parser.set_defaults(mode="local")
    args = parser.parse_args()

    apply_env()
    # Expose mode to the logger before any import-time configure calls.
    # NW_MODE is read by ad-hoc imports (e.g. next.config.ts via shell);
    # MODE is what pydantic-settings auto-binds to Settings.mode — needed
    # so the mode-aware Razorpay key/plan accessors (Settings.razorpay_*)
    # actually return the LIVE pair in prod. Without it, the field default
    # 'local' wins and prod silently uses test keys.
    import os as _os
    _os.environ["NW_MODE"] = args.mode
    _os.environ["MODE"] = args.mode
    configure_logging()
    s = get_settings()
    port = MODE_PORTS[args.mode]

    # ── Redis config (same for local and prod — no divergence) ──
    configure_redis()

    # ── Workers ──
    # Prod runs RQ workers; local does NOT. Local and prod share one Redis
    # queue (name: "noteweave"), so a local worker would compete for prod's
    # jobs and run them with local-mode env (possibly stale keys, wrong
    # workspace, dev-only settings). That caused real user-visible failures
    # (e.g. "insufficient_quota" after a prod key rotation because a local
    # worker still held the old key). Local mode now has no RQ workers —
    # hit prod if you need to exercise the pipeline.
    import os
    UVICORN_WORKERS = int(os.getenv("NW_UVICORN_WORKERS", "4"))   # async, hold WS connections
    RQ_WORKER_COUNT = int(os.getenv("NW_RQ_WORKERS", "8"))        # sync, run pipelines (CPU/IO bound)

    # Local mode: hot-reload requires single-process uvicorn (can't use --workers).
    use_reload = args.mode == "local"
    # Prod always spawns workers. Local doesn't by default (see history
    # above). For dev work, set NW_LOCAL_WORKERS=1 to temporarily spawn
    # local RQ workers — useful when testing pipeline changes end-to-end
    # before touching prod.
    spawn_rq = (
        args.mode == "prod"
        or (args.mode == "local" and os.getenv("NW_LOCAL_WORKERS", "0") == "1")
    )

    # Queue isolation: local workers subscribe to a separate queue so they
    # can never steal prod jobs.
    if args.mode == "local":
        queue_name = os.environ.setdefault("NW_QUEUE", "noteweave_local")
    else:
        queue_name = os.environ.setdefault("NW_QUEUE", "noteweave")

    worker_procs = _start_rq_workers(RQ_WORKER_COUNT, queue_name=queue_name) if spawn_rq else []
    pids = [p.pid for p in worker_procs]

    print(f"\n  Noteweave Backend [{args.mode.upper()}] — http://{s.host}:{port}")
    print(f"  Uvicorn: {'1 (reload)' if use_reload else str(UVICORN_WORKERS) + ' workers'}")
    if spawn_rq:
        note = " [NW_LOCAL_WORKERS=1]" if args.mode == "local" else ""
        print(f"  RQ Workers: {RQ_WORKER_COUNT} (PIDs: {pids}){note}")
    else:
        print(f"  RQ Workers: 0 (local mode — set NW_LOCAL_WORKERS=1 to enable)")
    print(f"  Redis: {s.redis_url}")
    print(f"  WS:    ws://...:{port}/ws/{{session_id}}?token=nw_ext_...\n")

    try:
        uvicorn.run(
            "main:app",
            host=s.host,
            port=port,
            workers=None if use_reload else UVICORN_WORKERS,
            reload=use_reload,
            # Keep the reloader away from files the server itself writes —
            # structlog's events.jsonl + RQ worker logs would otherwise form
            # a watchfiles feedback loop and drown stdout in "change detected".
            reload_dirs=["."] if use_reload else None,
            reload_excludes=[
                "logs/*",
                "logs/**/*",
                "graphify-out/*",
                "*.log",
                "*.jsonl",
                "__pycache__/*",
            ] if use_reload else None,
            timeout_keep_alive=0,  # Never kill long-lived WS connections
            ws_ping_interval=25,   # Match our heartbeat interval
            ws_ping_timeout=60,    # 60s before considering WS dead
        )
    finally:
        _stop_workers(worker_procs)
