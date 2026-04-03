"""
auth.py — Login/logout and token management.

Stores auth token in ~/.noteweave/token after login.
All server calls require this token as Bearer auth.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import requests
from rich.console import Console
from rich.prompt import Prompt

TOKEN_DIR = Path.home() / ".noteweave"
TOKEN_FILE = TOKEN_DIR / "token"

console = Console()


def get_token() -> str | None:
    """Read stored auth token. Returns None if not logged in."""
    if TOKEN_FILE.is_file():
        return TOKEN_FILE.read_text().strip()
    return None


def auth_headers() -> dict[str, str]:
    """Return Authorization headers for server calls."""
    token = get_token()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def is_logged_in() -> bool:
    return get_token() is not None


def login(server_url: str) -> bool:
    """Interactive login flow. Prompts for email/password, stores token."""
    console.print("\n[bold cyan]NoteWeave — Login[/bold cyan]\n")

    email = Prompt.ask("  Email")
    password = Prompt.ask("  Password", password=True)

    try:
        resp = requests.post(
            f"{server_url}/auth/login",
            json={"email": email, "password": password},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            token = data.get("token", "")
            if token:
                TOKEN_DIR.mkdir(parents=True, exist_ok=True)
                TOKEN_FILE.write_text(token)
                TOKEN_FILE.chmod(0o600)
                console.print(f"\n  [green]Logged in as {email}[/green]")
                plan = data.get("plan", "free")
                console.print(f"  [dim]Plan: {plan}[/dim]\n")
                return True
            else:
                console.print("\n  [red]Login failed: no token returned[/red]\n")
                return False
        elif resp.status_code == 401:
            console.print("\n  [red]Invalid email or password[/red]\n")
            return False
        elif resp.status_code == 404:
            # User doesn't exist — offer signup
            console.print("\n  [yellow]Account not found.[/yellow]")
            do_signup = Prompt.ask("  Create a new account?", choices=["yes", "no"], default="yes")
            if do_signup == "yes":
                return signup(server_url, email, password)
            return False
        else:
            console.print(f"\n  [red]Login failed: {resp.status_code} {resp.text}[/red]\n")
            return False
    except requests.ConnectionError:
        console.print(f"\n  [red]Cannot reach server at {server_url}[/red]\n")
        return False


def signup(server_url: str, email: str | None = None, password: str | None = None) -> bool:
    """Create a new account."""
    console.print("\n[bold cyan]NoteWeave — Sign Up[/bold cyan]\n")

    if not email:
        email = Prompt.ask("  Email")
    if not password:
        password = Prompt.ask("  Password", password=True)

    try:
        resp = requests.post(
            f"{server_url}/auth/signup",
            json={"email": email, "password": password},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            token = data.get("token", "")
            if token:
                TOKEN_DIR.mkdir(parents=True, exist_ok=True)
                TOKEN_FILE.write_text(token)
                TOKEN_FILE.chmod(0o600)
                console.print(f"\n  [green]Account created! Logged in as {email}[/green]")
                console.print(f"  [dim]Plan: {data.get('plan', 'free')}[/dim]\n")
                return True
        console.print(f"\n  [red]Signup failed: {resp.status_code} {resp.text}[/red]\n")
        return False
    except requests.ConnectionError:
        console.print(f"\n  [red]Cannot reach server at {server_url}[/red]\n")
        return False


def logout() -> None:
    """Remove stored token."""
    if TOKEN_FILE.is_file():
        TOKEN_FILE.unlink()
    console.print("  [green]Logged out.[/green]")
