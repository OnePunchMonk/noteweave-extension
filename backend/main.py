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

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.config import apply_env, get_settings, MODE_PORTS
from routes.health import router as health_router
from routes.auth import router as auth_router
from routes.chat import router as chat_router
from routes.agents import router as agents_router
from routes.websocket import router as ws_router
from routes.bfts import router as bfts_router
from routes.users import router as users_router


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NoteWeave Backend Server")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--local", action="store_const", const="local", dest="mode",
                       help="Run in local mode (port 7432)")
    group.add_argument("--prod", action="store_const", const="prod", dest="mode",
                       help="Run in prod mode (port 7433)")
    parser.set_defaults(mode="local")
    args = parser.parse_args()

    s = get_settings()
    port = MODE_PORTS[args.mode]

    print(f"\n  NoteWeave Backend [{args.mode.upper()}] — http://{s.host}:{port}")
    print(f"  Auth:  POST /auth/signup, /auth/login, /auth/google, /auth/verify-token")
    print(f"  Users: GET  /users/me, /users/me/usage, /users/me/tokens")
    print(f"  Agents: POST /agents/hypothesis, /agents/coding, /agents/draft, /agents/review")
    print(f"  WS:    ws://...:{port}/ws/{{session_id}}?token=nw_ext_... (pipeline)\n")
    uvicorn.run("main:app", host=s.host, port=port, reload=(args.mode == "local"))
