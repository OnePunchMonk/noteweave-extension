"""
main.py — FastAPI application entry point.

Start with:
  uvicorn main:app --host 0.0.0.0 --port 7432 --reload
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.config import apply_env, get_settings
from routes.health import router as health_router
from routes.websocket import router as ws_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Push env vars so noteweave modules pick up API keys before first import
    apply_env()
    yield


app = FastAPI(
    title="NoteWeave Extension Backend",
    description="Research pipeline backend for the NoteWeave VSCode extension.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(ws_router)


if __name__ == "__main__":
    s = get_settings()
    uvicorn.run("main:app", host=s.host, port=s.port, reload=True)
