"""
routes/cli_meta.py — Metadata + installer endpoints for the noteweave CLI.

The CLI is distributed as a Python sdist tarball installed via pipx (Option
A — single artifact, runs on any OS with Python 3.10+). Three endpoints:

  GET /cli/install.sh
  GET /cli/download           (alias of install.sh — supports
                               `curl noteweave.io/download/cli | sh` once
                               nginx maps /download/cli → backend /cli/download)
      Returns the installer shell script verbatim. install.sh detects Python,
      ensures pipx, then `pipx install <tarball_url>`.

  GET /cli/latest
      Returns the latest CLI version + the install one-liner. The CLI polls
      this on startup (24h cache) to surface an "update available" hint.

Binaries are NOT served from the backend — the tarball is hosted as a static
file by the marketing site at https://noteweave.io/downloads/cli/noteweave-cli-latest.tar.gz
(see frontend/main_webapp/start.sh --prod). This keeps multi-MB downloads off
the FastAPI worker pool.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cli", tags=["cli"])

_REPO_ROOT = Path("/home/yashwardhan/code/sanyam-noteweave-extension")
_INSTALL_SH = _REPO_ROOT / "frontend" / "cli" / "install.sh"


def _discover_latest_version() -> str:
    """Read CLI version from frontend/cli/src/noteweave_cli/__init__.py.
    Single source of truth — bump it there, the rest follows."""
    init = _REPO_ROOT / "frontend" / "cli" / "src" / "noteweave_cli" / "__init__.py"
    try:
        text = init.read_text("utf-8")
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "0.0.0"


def _serve_install_script() -> PlainTextResponse:
    if not _INSTALL_SH.is_file():
        raise HTTPException(status_code=500, detail="install.sh missing on server")
    return PlainTextResponse(_INSTALL_SH.read_text("utf-8"), media_type="text/x-shellscript")


@router.get("/install.sh", response_class=PlainTextResponse)
def get_install_script():
    return _serve_install_script()


@router.get("/download", response_class=PlainTextResponse)
def get_download_alias():
    """Alias so `curl noteweave.io/download/cli` (mapped via nginx to
    api.noteweave.io/cli/download) hands back the same installer bytes."""
    return _serve_install_script()


@router.get("/latest")
def get_latest_cli():
    return {
        "version": _discover_latest_version(),
        "install_command": "curl -sSL https://noteweave.io/download/cli | sh",
        "tarball_url": "https://noteweave.io/downloads/cli/noteweave-cli-latest.tar.gz",
        "changelog_url": "https://noteweave.io/blog.html",
    }
