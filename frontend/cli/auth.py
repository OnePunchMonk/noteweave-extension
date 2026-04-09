"""
auth.py — Login/logout and token verification.

Auth flow: user signs in on the NoteWeave dashboard (web), generates an
extension token (nw_ext_*), and pastes it here. No email/password in CLI.
"""
from __future__ import annotations

import os
import webbrowser
from pathlib import Path

import requests
from rich.console import Console
from rich.prompt import Prompt

TOKEN_DIR = Path.home() / ".noteweave"
TOKEN_FILE = TOKEN_DIR / "token"
DASHBOARD_URL = os.environ.get("NOTEWEAVE_DASHBOARD_URL", "http://localhost:3000")

console = Console()


def get_token() -> str | None:
    if TOKEN_FILE.is_file():
        return TOKEN_FILE.read_text().strip()
    return None


def auth_headers() -> dict[str, str]:
    token = get_token()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def is_logged_in() -> bool:
    return get_token() is not None


def _store_token(token: str) -> None:
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token)
    TOKEN_FILE.chmod(0o600)


def verify_token(server_url: str, token: str | None = None) -> dict | None:
    token = token or get_token()
    if not token:
        return None
    try:
        resp = requests.post(
            f"{server_url}/auth/verify-token",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json()
        return None
    except requests.ConnectionError:
        return None


def login(server_url: str) -> bool:
    """Interactive login — open dashboard or paste token."""
    console.print("\n[bold cyan]NoteWeave — Login[/bold cyan]\n")
    console.print("  Sign in on the NoteWeave dashboard, generate an extension")
    console.print("  token, and paste it below.\n")

    # Offer to open dashboard
    open_browser = Prompt.ask(
        "  Open dashboard in browser?",
        choices=["yes", "no"],
        default="yes",
    )
    if open_browser == "yes":
        url = f"{DASHBOARD_URL}/login"
        console.print(f"  Opening [link={url}]{url}[/link] ...")
        webbrowser.open(url)
        console.print("  [dim]Sign in → Dashboard → Extension Tokens → Generate → Copy[/dim]\n")

    # Prompt for token
    token = Prompt.ask("  Paste extension token")
    if not token or not token.startswith("nw_ext_"):
        console.print("\n  [red]Invalid token — must start with nw_ext_[/red]")
        console.print("  [dim]Get one from the dashboard: Extension Tokens → Generate[/dim]\n")
        return False

    info = verify_token(server_url, token)
    if info and info.get("valid"):
        _store_token(token)
        console.print(f"\n  [green]Connected as {info['email']}[/green]")
        console.print(f"  [dim]Plan: {info.get('plan', 'free')} | Usage: {info.get('tokens_used', 0):,}/{info.get('tokens_limit', 0):,}[/dim]\n")
        return True
    else:
        console.print("\n  [red]Token is invalid or expired.[/red]")
        console.print("  [dim]Generate a new one from the dashboard.[/dim]\n")
        return False


def status(server_url: str) -> None:
    """Show current auth status and usage."""
    token = get_token()
    if not token:
        console.print("  [yellow]Not logged in.[/yellow] Run /login to connect.\n")
        return

    info = verify_token(server_url, token)
    if info and info.get("valid"):
        console.print(f"  [green]Connected as {info['email']}[/green]")
        console.print(f"  Name: {info.get('name', '-')}")
        console.print(f"  Org:  {info.get('organization', '-')}")
        console.print(f"  Plan: {info.get('plan', 'free')}")
        console.print(f"  Usage: {info.get('tokens_used', 0):,} / {info.get('tokens_limit', 0):,}\n")
    else:
        console.print("  [red]Token is invalid or expired.[/red] Run /login to reconnect.\n")


def logout() -> None:
    if TOKEN_FILE.is_file():
        TOKEN_FILE.unlink()
    console.print("  [green]Logged out.[/green]")
