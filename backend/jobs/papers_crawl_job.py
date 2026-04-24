"""
jobs/papers_crawl_job.py — RQ job to crawl bioRxiv + medRxiv.

Enqueue from anywhere with:

    from redis import Redis
    from rq import Queue
    from core.config import get_settings

    conn = Redis.from_url(get_settings().redis_url)
    q = Queue("noteweave", connection=conn)
    q.enqueue("jobs.papers_crawl_job.run_papers_crawl", job_timeout=3600)

For a periodic schedule, wire this into your cron / rq-scheduler of choice.
The simpler option (matching CLAUDE.md's tmux pattern) is the
scripts/crawl_papers.sh loop — see that file's header.
"""
from __future__ import annotations

import logging

from services.search.fusion.crawler import run_crawl_job

logger = logging.getLogger(__name__)


def run_papers_crawl(max_days: int = 14) -> list[dict]:
    """RQ job entrypoint. Returns the per-server summary list."""
    logger.info("papers_crawl.start max_days=%d", max_days)
    out = run_crawl_job(max_days=max_days)
    logger.info("papers_crawl.done results=%s", out)
    return out
