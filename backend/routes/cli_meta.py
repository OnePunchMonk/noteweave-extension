"""
routes/cli_meta.py — Metadata + installer endpoints for the noteweave CLI.

Mirrors routes/extension_meta.py but for the standalone terminal client
(frontend/cli). Three endpoints:

  GET /cli/install.sh
      Returns the installer shell script (frontend/cli/install.sh). The
      marketing site serves this at https://noteweave.io/install.sh too —
      both URLs hand back the same bytes so users can `curl … | sh`
      against either origin.

  GET /cli/latest
      Returns the latest CLI version + the canonical install one-liner.
      The CLI polls this on startup (24h cache) to surface an "update
      available" hint.

  GET /cli/{os}/{arch}/noteweave
      Returns the prebuilt PyInstaller binary for the requested platform.
      The CLI's install.sh hits this through https://noteweave.io/downloads/cli/…
      which is symlinked to these files on the marketing site at prod restart.
      Backend keeps a copy here so curl-from-api also works.

Binaries are discovered from a small set of search paths the same way
extension_meta.py finds the VSIX: prod snapshot first, dev second.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cli", tags=["cli"])

_REPO_ROOT = Path("/home/yashwardhan/code/sanyam-noteweave-extension")

# Where install.sh lives (committed alongside the CLI source).
_INSTALL_SH = _REPO_ROOT / "frontend" / "cli" / "install.sh"

# Where built binaries land. Two locations, prod snapshot wins:
#   1. frontend/main_webapp/dist-prod/downloads/cli/{os}/{arch}/noteweave
#   2. frontend/cli/dist/noteweave-{os}-{arch}/noteweave  (build.sh output)
_BIN_SEARCH = [
    _REPO_ROOT / "frontend" / "main_webapp" / "dist-prod" / "downloads" / "cli",
    _REPO_ROOT / "frontend" / "main_webapp" / "downloads" / "cli",
    _REPO_ROOT / "frontend" / "cli" / "dist",
]

# Known-good os/arch pairs we ship. Anything else → 404 with a clear hint.
_SUPPORTED = {("linux", "x86_64"), ("linux", "aarch64"), ("darwin", "x86_64"), ("darwin", "aarch64")}


def _find_binary(os_name: str, arch: str) -> Path | None:
    """Resolve {os}/{arch}/noteweave under any of the search roots.
    Also accepts build.sh's flat layout: noteweave-{os}-{arch}/noteweave."""
    nested = Path(os_name) / arch / "noteweave"
    flat = Path(f"noteweave-{os_name}-{arch}") / "noteweave"
    for root in _BIN_SEARCH:
        for rel in (nested, flat):
            p = root / rel
            if p.is_file():
                return p
    return None


def _discover_latest_version() -> str:
    """Read CLI version from frontend/cli/src/noteweave_cli/__init__.py.
    Single source of truth — bumped manually like the extension's package.json."""
    init = _REPO_ROOT / "frontend" / "cli" / "src" / "noteweave_cli" / "__init__.py"
    try:
        text = init.read_text("utf-8")
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "0.0.0"


@router.get("/install.sh", response_class=PlainTextResponse)
def get_install_script():
    """Hand back the installer shell script verbatim."""
    if not _INSTALL_SH.is_file():
        raise HTTPException(status_code=500, detail="install.sh missing on server")
    return PlainTextResponse(_INSTALL_SH.read_text("utf-8"), media_type="text/x-shellscript")


@router.get("/latest")
def get_latest_cli():
    """Latest version + install command. CLI polls this once per day."""
    return {
        "version": _discover_latest_version(),
        "install_command": "curl -sSL https://noteweave.io/install.sh | sh",
        "changelog_url": "https://noteweave.io/blog.html",
    }


@router.get("/{os_name}/{arch}/noteweave")
def get_binary(os_name: str, arch: str):
    """Stream the prebuilt binary for the requested platform."""
    if (os_name, arch) not in _SUPPORTED:
        raise HTTPException(
            status_code=404,
            detail=(
                f"unsupported platform {os_name}/{arch}. supported: "
                f"{', '.join(f'{o}/{a}' for o, a in sorted(_SUPPORTED))}"
            ),
        )
    p = _find_binary(os_name, arch)
    if p is None:
        raise HTTPException(
            status_code=404,
            detail=f"binary for {os_name}/{arch} not yet published",
        )
    return FileResponse(
        p,
        media_type="application/octet-stream",
        filename="noteweave",
        headers={"X-NW-CLI-Version": _discover_latest_version()},
    )
