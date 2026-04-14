"""
core/redis_setup.py — Apply Redis config at server startup.

Same config for local and prod — no divergence. If it works locally,
it works in prod. Only worker count differs between modes.

Called once from main.py before accepting connections.
"""
from __future__ import annotations

import logging

from redis import Redis

from core.config import get_settings

logger = logging.getLogger(__name__)


def configure_redis() -> None:
    """Apply production-grade Redis config. Idempotent — safe to call on every startup."""
    s = get_settings()
    r = Redis.from_url(s.redis_url)

    try:
        # ── Memory ──
        # 4GB cap. All NoteWeave keys have TTLs, so LRU eviction is safe.
        r.config_set("maxmemory", "4gb")
        r.config_set("maxmemory-policy", "allkeys-lru")

        # ── Persistence ──
        # RDB snapshot every 15 min if at least 1 key changed.
        # pipeline_state (papers, drafts, experiment results from 10-20h runs)
        # is too valuable to lose on crash. Worst case: lose 15 min of work.
        r.config_set("save", "900 1")

        # ── Connections ──
        # 4 uvicorn workers + 8 RQ workers + pubsub subscribers + overhead
        r.config_set("maxclients", "1000")

        # ── Pub/sub buffer ──
        # Allow large backlogs for slow WS relay subscribers.
        # 256MB hard limit, 64MB soft limit with 60s timeout.
        r.config_set("client-output-buffer-limit",
                      "pubsub 268435456 67108864 60")

        info = r.info("memory")
        used = info.get("used_memory_human", "?")
        logger.info("Redis configured: maxmemory=4gb, policy=allkeys-lru, "
                     "save=900/1, maxclients=1000, used=%s", used)

    except Exception as e:
        # Non-fatal — Redis might not allow CONFIG SET (e.g. managed Redis).
        # Log and continue; the server still works with default config.
        logger.warning("Failed to configure Redis (might be managed/read-only): %s", e)
    finally:
        r.close()
