"""
main.py — NoteWeave backend server.

All business logic, API keys, agents, and LLM calls live here.
CLI and extension are thin clients that talk to this server.

Start with:
  python main.py --local   # port 7432 (default)
  python main.py --prod    # port 7433
  # or: uvicorn main:app --host 0.0.0.0 --port 7432 --reload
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
from routes.health import router as health_router
from routes.auth import router as auth_router
from routes.chat import router as chat_router
from routes.agents import router as agents_router
from routes.websocket import router as ws_router
from routes.bfts import router as bfts_router
from routes.users import router as users_router
from routes.transcribe import router as transcribe_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    apply_env()
    # Initialize the DB pool on startup
    from core.database import get_pool, close_pool
    await get_pool()
    yield
    await close_pool()


app = FastAPI(
    title="NoteWeave Backend",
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
                headers={"WWW-Authenticate": 'Basic realm="NoteWeave API"'},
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
                headers={"WWW-Authenticate": 'Basic realm="NoteWeave API"'},
                content="Invalid credentials",
            )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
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


def _start_rq_worker():
    """Spawn the RQ worker as a subprocess alongside the server."""
    import subprocess, sys, os
    env = os.environ.copy()
    return subprocess.Popen(
        [sys.executable, "worker.py"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NoteWeave Backend Server")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--local", action="store_const", const="local", dest="mode",
                       help="Run in local mode (port 7432)")
    group.add_argument("--prod", action="store_const", const="prod", dest="mode",
                       help="Run in prod mode (port 7433)")
    parser.set_defaults(mode="local")
    args = parser.parse_args()

    apply_env()
    s = get_settings()
    port = MODE_PORTS[args.mode]

    # Start RQ worker alongside the server
    worker_proc = _start_rq_worker()
    print(f"\n  NoteWeave Backend [{args.mode.upper()}] — http://{s.host}:{port}")
    print(f"  RQ Worker: PID {worker_proc.pid}")
    print(f"  Auth:  POST /auth/signup, /auth/login, /auth/google, /auth/verify-token")
    print(f"  Users: GET  /users/me, /users/me/usage, /users/me/tokens")
    print(f"  Agents: POST /agents/hypothesis, /agents/coding, /agents/draft, /agents/review")
    print(f"  WS:    ws://...:{port}/ws/{{session_id}}?token=nw_ext_... (pipeline)\n")

    try:
        uvicorn.run("main:app", host=s.host, port=port, reload=(args.mode == "local"))
    finally:
        worker_proc.terminate()
        worker_proc.wait(timeout=5)
