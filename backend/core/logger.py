"""
core/logger.py — Structured logging for the NoteWeave backend.

Writes JSONL to disk (one event per line) so operators can triage customer
issues with `lnav`, `jq`, or any JSON-aware viewer.

Two sinks:
  - events.jsonl        4-day retention, ALL events (DEBUG+)
  - events.errors.jsonl 4-day retention, WARNING+ only

Loki/Grafana (shipped from these files via Promtail) owns long-term retention.
The local JSONL files are just a Loki-independent fallback for lnav / jq.

Paths:
  - prod:  /home/yashwardhan/noteweave/prod/logs/
  - local: backend/logs/  (gitignored)

Usage:
    from core.logger import get_logger, bind_context
    log = get_logger(__name__)
    log.info("tool.call", agent="exploration", tool="search_papers", query="…")

    # At the top of a request/job, bind correlation IDs once:
    bind_context(session_id=sid, user_id=uid)
    # Every subsequent log line in this context inherits those fields.

Principles:
  - Event name is a stable dotted string ("llm.call", "tool.result") — grep-friendly.
  - Context (session_id, user_id, agent) is attached via contextvars so we
    don't have to thread it through every call site.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

import structlog

# ── Sink paths ────────────────────────────────────────────────────────────────

_PROD_DIR = Path("/home/yashwardhan/noteweave/prod/logs")
_LOCAL_DIR = Path(__file__).resolve().parent.parent / "logs"


def _log_dir() -> Path:
    """Pick the log directory based on NW_MODE (set by main.py)."""
    mode = os.environ.get("NW_MODE", "local").lower()
    return _PROD_DIR if mode == "prod" else _LOCAL_DIR


# ── Initialization ────────────────────────────────────────────────────────────

_INITIALIZED = False


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog + stdlib logging. Idempotent — safe to call multiple times.

    Call once per process (main.py for the web server, worker.py for RQ workers,
    and pipeline_job.py re-invokes to be safe since RQ forks).
    """
    global _INITIALIZED
    if _INITIALIZED:
        return

    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)

    # ── stdlib handlers (all structlog output flows through here) ──
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # Remove any pre-existing handlers so double-calls don't duplicate events
    for h in list(root.handlers):
        root.removeHandler(h)

    # ── structlog pipeline ──
    # Files always get JSON (so lnav/jq/grep work). Stdout gets pretty in
    # dev, JSON in prod. We run two separate structlog configs per-sink by
    # using ProcessorFormatter: stdlib handlers receive the raw event dict
    # and each handler's formatter renders it its own way.
    is_prod = os.environ.get("NW_MODE", "local").lower() == "prod"

    def _iso_ist(_, __, event_dict):
        # IST ISO-8601 with explicit +05:30 offset. Writing UTC was rejected
        # because we operate in IST; writing a naive local timestamp was
        # rejected by Loki as "too new" (it parsed the naive string as UTC,
        # 5.5h in the future). Explicit offset is the compromise — lnav/jq
        # see IST, Loki parses the offset and stores correctly.
        from datetime import datetime, timezone, timedelta
        ist = timezone(timedelta(hours=5, minutes=30))
        event_dict["timestamp"] = datetime.now(ist).isoformat(timespec="microseconds")
        return event_dict

    pre_chain = [
        structlog.contextvars.merge_contextvars,       # pulls bound session_id/user_id
        structlog.processors.add_log_level,
        _iso_ist,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    json_formatter = structlog.stdlib.ProcessorFormatter(
        processor=structlog.processors.JSONRenderer(),
        foreign_pre_chain=pre_chain,
    )
    console_formatter = structlog.stdlib.ProcessorFormatter(
        processor=structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty() and not is_prod),
        foreign_pre_chain=pre_chain,
    )

    # All events, 4d retention — always JSON
    all_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "events.jsonl",
        when="midnight",
        backupCount=4,
        encoding="utf-8",
        utc=False,
    )
    all_handler.setLevel(logging.DEBUG)
    all_handler.setFormatter(json_formatter)
    all_handler.suffix = "%Y-%m-%d"
    root.addHandler(all_handler)

    # Errors only, 4d retention — always JSON
    err_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "events.errors.jsonl",
        when="midnight",
        backupCount=4,
        encoding="utf-8",
        utc=False,
    )
    err_handler.setLevel(logging.WARNING)
    err_handler.setFormatter(json_formatter)
    err_handler.suffix = "%Y-%m-%d"
    root.addHandler(err_handler)

    # Stdout — pretty in dev, JSON in prod
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    stdout_handler.setFormatter(json_formatter if is_prod else console_formatter)
    root.addHandler(stdout_handler)

    # Quiet down chatty libraries — we don't need a log line for every httpx call.
    # watchfiles is especially loud (INFO "N change detected" every poll even when
    # the change is in an excluded path like logs/*.jsonl); only its WARNING
    # "Reloading..." line is worth seeing in dev.
    for noisy in (
        "httpx", "httpcore", "urllib3", "asyncio", "openai._base_client",
        "watchfiles", "watchfiles.main", "watchfiles.watcher",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    structlog.configure(
        processors=pre_chain + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    _INITIALIZED = True


# ── Public API ────────────────────────────────────────────────────────────────

def get_logger(name: str = "noteweave") -> structlog.stdlib.BoundLogger:
    """Return a structlog logger. Call configure_logging() first (main.py does)."""
    if not _INITIALIZED:
        configure_logging()
    return structlog.get_logger(name)


def bind_context(**kwargs) -> None:
    """Attach key/value pairs to every subsequent log line in this context.

    Call at the top of a request or job with session_id + user_id. structlog
    uses contextvars under the hood, so this is async-safe and survives
    task boundaries within the same asyncio event loop.
    """
    structlog.contextvars.bind_contextvars(**kwargs)


def clear_context() -> None:
    """Clear all bound context vars. Call at the end of a job."""
    structlog.contextvars.clear_contextvars()
