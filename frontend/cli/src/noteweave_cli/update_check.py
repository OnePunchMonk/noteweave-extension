"""24h-cached update check, mirroring UpdateChecker.ts."""
from __future__ import annotations

import time
from typing import Optional

from . import __version__, config
from .http_client import HttpClient


def _parse_semver(v: str) -> tuple[int, int, int] | None:
    parts = v.strip().lstrip("v").split(".")
    if len(parts) < 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def maybe_show_update(http: HttpClient) -> Optional[str]:
    cache = config.get("update_check") or {}
    last = cache.get("ts", 0)
    if time.time() - last < 24 * 3600 and cache.get("data"):
        info = cache["data"]
    else:
        info = http.latest_cli()
        if info:
            config.set_("update_check", {"ts": int(time.time()), "data": info})
    if not info:
        return None
    latest = _parse_semver(info.get("version") or "")
    current = _parse_semver(__version__)
    if not latest or not current or latest <= current:
        return None
    install_cmd = info.get("install_command") or "curl -sSL https://noteweave.io/install.sh | sh"
    return (
        f"[nw.warning]update available:[/] {__version__} → {info.get('version')}\n"
        f"  run [nw.primary]{install_cmd}[/] to upgrade"
    )
