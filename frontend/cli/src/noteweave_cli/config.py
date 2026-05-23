from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

DEFAULT_SERVER = "https://api.noteweave.io"
DEFAULT_DASHBOARD = "https://apps.noteweave.io"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    p = Path(base) / "noteweave"
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def _config_path() -> Path:
    return config_dir() / "config.json"


def load() -> dict:
    p = _config_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save(data: dict) -> None:
    p = _config_path()
    p.write_text(json.dumps(data, indent=2), "utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def get(key: str, default=None):
    return load().get(key, default)


def set_(key: str, value) -> None:
    d = load()
    d[key] = value
    save(d)


def server_url() -> str:
    return os.environ.get("NOTEWEAVE_SERVER") or get("server_url") or DEFAULT_SERVER


def dashboard_url() -> str:
    return os.environ.get("NOTEWEAVE_DASHBOARD") or get("dashboard_url") or DEFAULT_DASHBOARD


def instance_id() -> str:
    v = get("instance_id")
    if not v:
        v = f"cli_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        set_("instance_id", v)
    return v


def session_id_for(workspace: str) -> str:
    sessions = get("sessions") or {}
    return sessions.get(workspace) or "current"


def set_session_id(workspace: str, sid: str) -> None:
    sessions = get("sessions") or {}
    sessions[workspace] = sid
    set_("sessions", sessions)
