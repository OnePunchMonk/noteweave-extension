"""
api/app.py
==========
FastAPI application factory.

Creates and configures the app with:
    - CORS middleware (for Streamlit UI)
    - All route routers
    - Exception handlers
    - Startup logging

Usage:
    # Development:
    uvicorn api.app:app --reload --port 8100

    # Or programmatic:
    from api import create_app
    app = create_app()
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .routes import auth_router, health_router, runs_router

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lifespan — startup / shutdown hooks
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle hooks."""
    # Startup
    logger.info("=" * 60)
    logger.info("ResXiv API starting up")
    logger.info("=" * 60)

    # Pre-warm config + storage
    from .deps import get_config, get_storage
    cfg = get_config()
    storage = get_storage()
    logger.info("Config loaded. Runs dir: %s", cfg.storage.runs_dir)
    logger.info("Storage initialized: %s", storage.base_dir)

    yield

    # Shutdown
    logger.info("ResXiv API shutting down")


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    """Build the FastAPI application."""
    application = FastAPI(
        title="ResXiv Pipeline API",
        description=(
            "Granular access to every stage of the ResXiv research pipeline.\n\n"
            "Authenticate with `X-API-Token` header. "
            "Generate tokens via `auth.generate_token()`."
        ),
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # -- CORS for Streamlit / local dev --
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:8501",     # Streamlit default
            "http://localhost:3000",     # Dev frontend
            "http://127.0.0.1:8501",
            "http://127.0.0.1:3000",
            "*",                         # Allow all in dev — tighten in prod
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # -- Routers --
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(runs_router)

    # -- Exception handlers --
    @application.exception_handler(FileNotFoundError)
    async def file_not_found_handler(request: Request, exc: FileNotFoundError):
        return JSONResponse(
            status_code=404,
            content={"detail": str(exc)},
        )

    @application.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError):
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc)},
        )

    @application.exception_handler(Exception)
    async def general_error_handler(request: Request, exc: Exception):
        logger.error("Unhandled error: %s", exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal server error: {type(exc).__name__}"},
        )

    return application


# ---------------------------------------------------------------------------
# Module-level app instance (for uvicorn / import)
# ---------------------------------------------------------------------------

app = create_app()
