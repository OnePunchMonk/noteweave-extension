# Community 25

> 12 nodes

## Key Concepts

- **logger.py** (6 connections) — `backend/core/logger.py`
- **configure_logging()** (4 connections) — `backend/core/logger.py`
- **_log_dir()** (3 connections) — `backend/core/logger.py`
- **get_logger()** (3 connections) — `backend/core/logger.py`
- **bind_context()** (2 connections) — `backend/core/logger.py`
- **clear_context()** (2 connections) — `backend/core/logger.py`
- **core/logger.py — Structured logging for the Noteweave backend.  Writes JSONL to** (1 connections) — `backend/core/logger.py`
- **Pick the log directory based on NW_MODE (set by main.py).** (1 connections) — `backend/core/logger.py`
- **Configure structlog + stdlib logging. Idempotent — safe to call multiple times.** (1 connections) — `backend/core/logger.py`
- **Return a structlog logger. Call configure_logging() first (main.py does).** (1 connections) — `backend/core/logger.py`
- **Attach key/value pairs to every subsequent log line in this context.      Call a** (1 connections) — `backend/core/logger.py`
- **Clear all bound context vars. Call at the end of a job.** (1 connections) — `backend/core/logger.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/core/logger.py`

## Audit Trail

- EXTRACTED: 26 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*