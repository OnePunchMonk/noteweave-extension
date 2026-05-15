"""
routes/extension_meta.py — Metadata about the VS Code extension that the
extension itself polls on startup.

Why this exists: Cursor, Windsurf, VSCodium, code-server etc. install the
Noteweave extension via a curl one-liner (see frontend/main_webapp/index.html)
because they don't share VS Code's marketplace. With no marketplace pipeline
to push updates, users stay stuck on whatever version they curl'd. This
endpoint lets the extension show an "Update available" prompt + the exact
curl command they should run.

The "latest" version we report here is read from the same VSIX that the
marketing site serves at /downloads/noteweave-latest.vsix. The filename
encodes the version (e.g. noteweave-0.2.33.vsix), and the marketing site's
start.sh copies the highest-version .vsix into noteweave-latest.vsix on
prod restart. So a single source of truth: bump the package.json version,
rebuild the VSIX, restart nw-main-webapp-prod, and every extension client
sees the new version on its next poll.

Endpoint is public (no auth) — version info is non-sensitive and lots of
not-yet-signed-in clients (fresh installs) need to read it.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from fastapi import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/extension", tags=["extension"])


# Where the marketing site keeps the served VSIX files. We look in the prod
# snapshot first (what real users download), falling back to the live working
# tree for local dev. Both contain `noteweave-X.Y.Z.vsix` files; the highest
# version wins.
_VSIX_SEARCH_PATHS = [
    Path("/home/yashwardhan/code/sanyam-noteweave-extension/frontend/main_webapp/dist-prod/downloads"),
    Path("/home/yashwardhan/code/sanyam-noteweave-extension/frontend/main_webapp/downloads"),
    Path("/home/yashwardhan/code/sanyam-noteweave-extension/frontend/extension"),
]

_VSIX_RE = re.compile(r"noteweave-(\d+)\.(\d+)\.(\d+)\.vsix$")


def _semver_tuple(name: str) -> tuple[int, int, int] | None:
    m = _VSIX_RE.match(name)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _discover_latest_version() -> str:
    """Scan the candidate dirs for noteweave-*.vsix, return the highest
    semver. Falls back to a hardcoded floor so the endpoint never 500s."""
    best: tuple[int, int, int] | None = None
    for d in _VSIX_SEARCH_PATHS:
        if not d.exists():
            continue
        try:
            for p in d.iterdir():
                v = _semver_tuple(p.name)
                if v and (best is None or v > best):
                    best = v
        except OSError as e:
            logger.warning("extension_meta: scan failed for %s: %s", d, e)
    if best is None:
        # Conservative floor: known-published version at the time this file
        # was written. Prefer telling the client an older-than-actual version
        # over crashing the update check.
        return "0.2.32"
    return f"{best[0]}.{best[1]}.{best[2]}"


# IDEs where VS Code Marketplace handles updates natively — they should
# NEVER see the curl-based update prompt. Keyed by vscode.env.uriScheme.
_MARKETPLACE_SCHEMES = {"vscode", "vscode-insiders"}


@router.get("/latest")
def get_latest_extension():
    """Return the latest published extension version + the curl one-liner the
    user should run to update on each fork.

    The extension picks the right `install_command` based on its own
    `vscode.env.uriScheme`. Schemes not listed here fall back to the
    `default` command which uses `code --install-extension`.
    """
    version = _discover_latest_version()
    base_curl = (
        "curl -sL https://noteweave.io/downloads/noteweave-latest.vsix "
        "-o /tmp/noteweave.vsix"
    )
    cleanup = "rm /tmp/noteweave.vsix"

    return {
        "version": version,
        "vsix_url": "https://noteweave.io/downloads/noteweave-latest.vsix",
        "changelog_url": "https://noteweave.io/blog.html",
        # Forks where we KNOW the marketplace handles updates and we should
        # suppress the prompt entirely.
        "marketplace_schemes": sorted(_MARKETPLACE_SCHEMES),
        "install_commands": {
            "cursor":   f"{base_curl} && cursor --install-extension /tmp/noteweave.vsix && {cleanup}",
            "windsurf": f"{base_curl} && windsurf --install-extension /tmp/noteweave.vsix && {cleanup}",
            "vscodium": f"{base_curl} && codium --install-extension /tmp/noteweave.vsix && {cleanup}",
            "trae":     f"{base_curl} && trae --install-extension /tmp/noteweave.vsix && {cleanup}",
            "default":  f"{base_curl} && code --install-extension /tmp/noteweave.vsix && {cleanup}",
        },
    }
