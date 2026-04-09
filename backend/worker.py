"""
worker.py — RQ worker entry point.

Usage:
    python worker.py                    # single worker
    python worker.py --burst            # process queue then exit
"""
from __future__ import annotations

import sys

from redis import Redis
from rq import Worker, Queue

from core.config import apply_env, get_settings


def main():
    apply_env()
    s = get_settings()
    conn = Redis.from_url(s.redis_url)
    queues = [Queue("noteweave", connection=conn)]

    burst = "--burst" in sys.argv

    worker = Worker(queues, connection=conn)
    worker.work(burst=burst)


if __name__ == "__main__":
    main()
