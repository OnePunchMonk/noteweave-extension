"""noteweave CLI entry point."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from getpass import getpass
from pathlib import Path

from rich.console import Console

from . import __version__, auth, config
from .app import NoteweaveApp
from .theme import NW_THEME


def _login_interactive(server: str, dashboard: str, console: Console) -> dict | None:
    console.print(
        f"\n[bold]sign in to noteweave[/bold]\n"
        f"1. open [link={dashboard}/dashboard/tokens]{dashboard}/dashboard/tokens[/link]\n"
        f"2. generate an extension token (starts with [bold]nw_ext_[/bold])\n"
        f"3. paste it below\n"
    )
    try:
        token = getpass("token: ").strip()
    except (EOFError, KeyboardInterrupt):
        console.print("[red]cancelled.[/red]")
        return None
    if not token.startswith("nw_ext_"):
        console.print("[red]token must start with nw_ext_[/red]")
        return None
    info = auth.verify_token(server, token)
    if not info:
        console.print("[red]token rejected by server.[/red]")
        return None
    auth.store_token(token)
    console.print(f"[green]✓ logged in as {info.get('email')}[/green]")
    return info


def _resolve_workspace(arg: str | None) -> str:
    if arg:
        return os.path.abspath(os.path.expanduser(arg))
    stored = config.get("workspace")
    if stored and Path(stored).is_dir():
        return stored
    return os.getcwd()


def cli_main() -> None:
    parser = argparse.ArgumentParser(prog="noteweave", description="Noteweave terminal")
    parser.add_argument("--version", action="version", version=f"noteweave {__version__}")
    parser.add_argument("-w", "--workspace", help="workspace directory (default: cwd)")
    parser.add_argument("--server", help="backend URL (default: from config / api.noteweave.io)")
    parser.add_argument("--logout", action="store_true", help="clear stored token and exit")
    parser.add_argument("--login", action="store_true", help="prompt for token and exit")
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    args = parser.parse_args()

    if args.debug:
        logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)

    if args.server:
        config.set_("server_url", args.server)

    console = Console(theme=NW_THEME)

    if args.logout:
        auth.clear_token()
        console.print("[green]logged out.[/green]")
        return

    server = config.server_url()
    dashboard = config.dashboard_url()

    if args.login or not auth.is_logged_in():
        info = _login_interactive(server, dashboard, console)
        if not info:
            sys.exit(1)
        if args.login:
            return
    else:
        token = auth.get_token() or ""
        info = auth.verify_token(server, token)
        if not info:
            console.print("[yellow]stored token rejected, re-authenticate.[/yellow]")
            info = _login_interactive(server, dashboard, console)
            if not info:
                sys.exit(1)

    workspace = _resolve_workspace(args.workspace)
    config.set_("workspace", workspace)

    app = NoteweaveApp(workspace=workspace, server=server, user=info)
    app.run()
