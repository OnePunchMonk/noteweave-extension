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

    # SimpleWorker (not Worker) so jobs run in-process without forking.
    # PyTorch / onnxruntime CUDA contexts can't survive os.fork() — the
    # default Worker forks per job, then any GPU-backed model init raises
    # "Cannot re-initialize CUDA in forked subprocess." With SimpleWorker
    # GPU state stays warm across jobs and CUDA is never re-init'd.
    # Tradeoff: a job that crashes hard (segfault) takes down the worker;
    # but main.py supervises and the tmux loop is the floor — workers
    # restart on segfault, just slower than Worker's fork-per-job recovery.
    worker = SimpleWorker(queues, connection=conn)
    worker.work(burst=burst)


if __name__ == "__main__":
    main()
