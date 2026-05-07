"""
worker.py — RQ worker entry point.

Usage:
    python worker.py                    # single worker
    python worker.py --burst            # process queue then exit
    python worker.py --worker-id=3      # identify in logs
"""
from __future__ import annotations

import sys

from redis import Redis
from rq import Queue, SimpleWorker

from core.config import apply_env, get_settings
from core.logger import configure_logging, bind_context, get_logger


def main():
    import os

    apply_env()
    configure_logging()

    worker_id = "unknown"
    for arg in sys.argv[1:]:
        if arg.startswith("--worker-id="):
            worker_id = arg.split("=", 1)[1]
    bind_context(process="rq-worker", worker_id=worker_id)
    get_logger(__name__).info("worker.start", worker_id=worker_id)

    s = get_settings()
    conn = Redis.from_url(s.redis_url)

    # Queue name: NW_QUEUE overrides. Prod defaults to "noteweave"; local
    # (when NW_LOCAL_WORKERS=1) defaults to "noteweave_local" so it can't
    # accidentally claim prod jobs.
    queue_name = os.environ.get("NW_QUEUE") or "noteweave"
    queues = [Queue(queue_name, connection=conn)]

    burst = "--burst" in sys.argv

    # Preload native_search embedding model once at worker startup. Without
    # this, the FIRST search_papers job a worker picks up pays the ~10-15s
    # MiniLM-on-GPU warmup cost. Workers stay alive forever, so loading
    # once at boot is the right tradeoff. Set NW_SKIP_EMBED_PRELOAD=1 to
    # disable (e.g. for workers that won't ever do paper search).
    if os.environ.get("NW_SKIP_EMBED_PRELOAD", "").lower() not in ("1", "true", "yes"):
        _preload_embedding_model(worker_id)

    # SimpleWorker (not Worker) so jobs run in-process without forking.
    # PyTorch's CUDA context can't survive os.fork() — the default Worker
    # forks per job, then native_search.embedder.get_model() raises
    # "Cannot re-initialize CUDA in forked subprocess." With SimpleWorker
    # the preloaded MiniLM model stays warm and CUDA is never re-init'd.
    # Tradeoff: a job that crashes hard (segfault) takes down the worker;
    # but main.py supervises and the tmux loop is the floor — workers
    # restart on segfault, just slower than Worker's fork-per-job recovery.
    worker = SimpleWorker(queues, connection=conn)
    worker.work(burst=burst)


def _preload_embedding_model(worker_id: str) -> None:
    """Eagerly load the sentence-transformers model used by native arxiv
    search. Logs a warning instead of crashing if anything fails — the
    worker should still be able to do non-search jobs."""
    log = get_logger(__name__)
    try:
        import sys as _sys
        from pathlib import Path as _P
        # native_search is a sibling repo; importing it requires the path
        # to be on sys.path before the import.
        native_path = _P("/home/yashwardhan/code/Baseline testing")
        if str(native_path) not in _sys.path:
            _sys.path.insert(0, str(native_path))
        import time as _time
        from native_search import embedder  # type: ignore
        t0 = _time.monotonic()
        embedder.get_model()  # singleton — loads MiniLM onto GPU/CPU
        # Force a tiny encode to pay the kernel-warmup cost too
        embedder.embed_query("warmup")
        dt = _time.monotonic() - t0
        log.info("embed_model.preload", worker_id=worker_id, elapsed_s=round(dt, 2))
    except Exception as e:
        log.warning(
            "embed_model.preload_failed",
            worker_id=worker_id,
            error=f"{type(e).__name__}: {e}",
        )


if __name__ == "__main__":
    main()
