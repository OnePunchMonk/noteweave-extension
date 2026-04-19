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
from rq import Worker, Queue

from core.config import apply_env, get_settings
from core.logger import configure_logging, bind_context, get_logger


def main():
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
    queues = [Queue("noteweave", connection=conn)]

    burst = "--burst" in sys.argv

    worker = Worker(queues, connection=conn)
    worker.work(burst=burst)


if __name__ == "__main__":
    main()
