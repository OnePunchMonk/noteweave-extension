"""
NoteWeave CLI — Terminal client.

HTTP for: auth, health, chat (SSE streaming)
WebSocket for: full ReACT agent pipeline

Slash commands:
  /login, /logout         — auth
  /health, /status        — server status
  /files [pattern]        — list workspace files
  /read <path>            — read and display a file
  /add <path>             — add file to context for next message
  /context                — show attached context files
  /clear                  — clear context + chat history
  /workspace              — show workspace path
  /help                   — show all commands
  /quit                   — exit

@ file mentions:
  @filename.py            — attach file to context (tab-completion)
  @                       — browse all workspace files
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import os

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

console = Console()
DEFAULT_SERVER = "http://localhost:7432"


def cli_main() -> None:
    parser = argparse.ArgumentParser(prog="noteweave", description="NoteWeave CLI")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="Backend server URL")
    parser.add_argument("command", nargs="?", default=None)

    args = parser.parse_args()
    server = args.server

    # Everything happens inside the REPL
    asyncio.run(_repl(server))


def _check_health(server: str) -> None:
    import requests
    try:
        console.print(f"[green]{requests.get(f'{server}/health', timeout=3).text}[/green]")
    except Exception:
        console.print(f"[red]Server not reachable at {server}[/red]")


async def _repl(server: str) -> None:
    from cli.auth import is_logged_in, login, auth_headers
    from cli.client import NoteWeaveClient

    os.system("clear" if os.name == "posix" else "cls")
    _print_banner()

    if not is_logged_in():
        console.print("[yellow]You need to log in first.[/yellow]\n")
        if not login(server):
            return

    headers = auth_headers()
    client = NoteWeaveClient(server, headers, console)

    if client.health() == "unreachable":
        console.print(f"[red]Server not reachable at {server}[/red]")
        return

    console.print(f"[green]Connected to {server}[/green]")

    # ── Workspace setup ──────────────────────────────────────────────────
    workspace = _setup_workspace()
    os.chdir(workspace)

    # Initialize terminal session (tmux if available)
    from cli.executor import init_terminal
    init_terminal(workspace)

    # Scan workspace for existing files and prior context
    _scan_workspace(workspace)

    console.print("[dim]Type a message to chat, @ to attach files, /help for commands.[/dim]\n")

    # Session state
    chat_history: list[dict] = []
    context_files: list[str] = []  # paths of attached files
    ws_connected = False

    while True:
        try:
            # Show context indicator in prompt
            ctx_indicator = f" [dim cyan]({len(context_files)} files)[/dim cyan]" if context_files else ""
            user_input = await asyncio.get_event_loop().run_in_executor(
                None, lambda: console.input(f"[bold cyan]NoteWeave >[/bold cyan]{ctx_indicator} ")
            )
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]Goodbye.[/dim]")
            break

        text = user_input.strip()
        if not text:
            continue

        low = text.lower()

        # ── Slash commands ────────────────────────────────────────────────
        if low in ("/quit", "/exit", "quit", "exit"):
            console.print("[dim]Goodbye.[/dim]")
            break

        if low in ("/help", "?"):
            _print_help()
            continue

        if low == "/login":
            from cli.auth import login as do_login
            if do_login(server):
                headers = auth_headers()
                client = NoteWeaveClient(server, headers, console)
                console.print("[green]Logged in.[/green]")
            continue

        if low == "/logout":
            from cli.auth import logout
            logout()
            console.print("[dim]Logged out. Use /login to sign in again.[/dim]")
            continue

        if low in ("/status", "/health"):
            console.print(f"[dim]{client.health()}[/dim]")
            continue

        if low == "/workspace":
            console.print(f"[dim]{workspace}[/dim]")
            continue

        if low.startswith("/workspace set "):
            new_path = os.path.expanduser(text[15:].strip())
            if not os.path.isabs(new_path):
                new_path = os.path.abspath(new_path)
            os.makedirs(new_path, exist_ok=True)
            workspace = new_path
            os.chdir(workspace)
            console.print(f"[green]Workspace set to: {workspace}[/green]")
            continue

        if low.startswith("/workspace create "):
            name = text[18:].strip()
            new_path = os.path.join(os.path.expanduser("~/noteweave_workspaces"), name)
            os.makedirs(new_path, exist_ok=True)
            workspace = new_path
            os.chdir(workspace)
            console.print(f"[green]Created workspace: {workspace}[/green]")
            continue

        if low.startswith("/bash ") or low.startswith("! "):
            cmd = text[6:].strip() if low.startswith("/bash ") else text[2:].strip()
            if cmd:
                from cli.executor import run_code
                run_code(cmd, workspace)
            continue

        if low.startswith("/files"):
            pattern = text[6:].strip() or "**/*"
            _list_files(workspace, pattern)
            continue

        if low.startswith("/read "):
            path = text[6:].strip()
            _read_file(workspace, path)
            continue

        if low.startswith("/add "):
            path = text[5:].strip()
            matches = _resolve_path(workspace, path)
            if matches:
                for m in matches:
                    if m not in context_files:
                        context_files.append(m)
                        console.print(f"[green]+ {m}[/green]")
                    else:
                        console.print(f"[dim]Already added: {m}[/dim]")
            else:
                console.print(f"[red]No files match: {path}[/red]")
            continue

        if low == "/context":
            if context_files:
                console.print("[bold]Attached context files:[/bold]")
                for f in context_files:
                    console.print(f"  [cyan]{f}[/cyan]")
            else:
                console.print("[dim]No files attached. Use /add <path> or @filename[/dim]")
            continue

        if low == "/clear":
            context_files.clear()
            chat_history.clear()
            console.print("[dim]Context and chat history cleared.[/dim]")
            continue

        # ── @ file mentions ───────────────────────────────────────────────
        if "@" in text and not text.startswith("@pipeline") and not text.startswith("@hypothesis") and not text.startswith("@coding") and not text.startswith("@draft") and not text.startswith("@review"):
            text, new_files = _extract_at_mentions(workspace, text)
            for f in new_files:
                if f not in context_files:
                    context_files.append(f)
                    console.print(f"[green]+ {f}[/green]")

        # ── @ agent routing → WS pipeline ────────────────────────────────
        if text.startswith("@"):
            if not ws_connected:
                session_id = f"cli_{os.getpid()}"
                ws_connected = await client.connect_ws(session_id)
                if not ws_connected:
                    continue

            parts = text.split(" ", 1)
            agent = parts[0][1:]
            rest = parts[1] if len(parts) > 1 else ""

            # Attach context files to the message
            if context_files:
                file_context = _build_file_context(workspace, context_files)
                rest = f"{file_context}\n\n{rest}" if rest else file_context

            if agent == "pipeline":
                await client.run_pipeline(rest or "Start the full research pipeline")
            else:
                await client.run_pipeline(f"Route to {agent} agent: {rest}")
            continue

        # ── Default: chat via HTTP + SSE ──────────────────────────────────
        # Attach context files if any
        message = text
        if context_files:
            file_context = _build_file_context(workspace, context_files)
            message = f"{file_context}\n\n{text}"

        response = client.chat(message, chat_history)
        if response:
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": response})

    if ws_connected:
        await client.disconnect_ws()


# ── Workspace setup ───────────────────────────────────────────────────────────

WORKSPACE_CONFIG = os.path.expanduser("~/.noteweave/workspace")

def _setup_workspace() -> str:
    """Interactive workspace setup on first run, or load saved workspace."""
    # Check for saved workspace
    if os.path.isfile(WORKSPACE_CONFIG):
        saved = open(WORKSPACE_CONFIG).read().strip()
        if os.path.isdir(saved):
            return saved

    console.print("\n[bold]Workspace Setup[/bold]")
    console.print("[dim]Where should NoteWeave store research files?[/dim]\n")
    console.print("  [bold]1.[/bold] Use current directory: [cyan]" + os.getcwd() + "[/cyan]")
    console.print("  [bold]2.[/bold] Create new workspace")
    console.print("  [bold]3.[/bold] Enter custom path\n")

    from rich.prompt import Prompt
    choice = Prompt.ask("Choose", choices=["1", "2", "3"], default="1")

    if choice == "1":
        ws = os.getcwd()
    elif choice == "2":
        name = Prompt.ask("Workspace name", default="my-research")
        ws = os.path.join(os.path.expanduser("~/noteweave_workspaces"), name)
        os.makedirs(ws, exist_ok=True)
        console.print(f"[green]Created: {ws}[/green]")
    else:
        path = Prompt.ask("Path")
        ws = os.path.expanduser(path)
        os.makedirs(ws, exist_ok=True)

    # Save for next time
    os.makedirs(os.path.dirname(WORKSPACE_CONFIG), exist_ok=True)
    with open(WORKSPACE_CONFIG, "w") as f:
        f.write(ws)

    return ws


def _scan_workspace(workspace: str) -> None:
    """Scan workspace and show what's there — like a checkpoint resume."""
    nw_dir = os.path.join(workspace, ".noteweave")
    has_context = os.path.isdir(nw_dir) and any(
        f.startswith("context_") for f in os.listdir(nw_dir) if os.path.isfile(os.path.join(nw_dir, f))
    )

    console.print(f"\n[bold]Workspace:[/bold] [cyan]{workspace}[/cyan]")

    if has_context:
        console.print("[green]Prior NoteWeave work found:[/green]")
        stages = {"plan": "📋", "hypothesis": "🔬", "coding": "⚙", "draft": "✍", "review": "📝"}
        for stage, icon in stages.items():
            ctx_file = os.path.join(nw_dir, f"context_{stage}.md")
            if os.path.isfile(ctx_file):
                size = os.path.getsize(ctx_file)
                console.print(f"  {icon} {stage}: [green]done[/green] ({size:,} bytes)")
            else:
                console.print(f"  {icon} {stage}: [dim]pending[/dim]")
        console.print("[dim]Agents will auto-load prior context to continue where you left off.[/dim]")
    else:
        # Count files in workspace
        file_count = sum(1 for _ in glob.iglob(os.path.join(workspace, "**/*"), recursive=True)
                         if os.path.isfile(_) and ".git" not in _ and "__pycache__" not in _)
        if file_count > 0:
            console.print(f"[dim]{file_count} files found — agents will use them as context.[/dim]")
        else:
            console.print("[dim]Empty workspace — fresh start.[/dim]")
    console.print()


# ── File utilities ────────────────────────────────────────────────────────────

def _list_files(workspace: str, pattern: str = "**/*") -> None:
    """List files matching a glob pattern in the workspace."""
    matches = sorted(glob.glob(os.path.join(workspace, pattern), recursive=True))
    # Filter out common noise
    filtered = [
        os.path.relpath(m, workspace) for m in matches
        if os.path.isfile(m)
        and "node_modules" not in m
        and "__pycache__" not in m
        and ".git/" not in m
        and not m.endswith(".pyc")
    ][:50]

    if not filtered:
        console.print("[dim]No files found.[/dim]")
        return

    t = Table(title=f"Files ({len(filtered)} shown)", show_header=False, padding=(0, 1))
    t.add_column(style="cyan")
    for f in filtered:
        t.add_row(f)
    console.print(t)


def _read_file(workspace: str, path: str) -> None:
    """Read and display a file with syntax highlighting."""
    full = os.path.join(workspace, path) if not os.path.isabs(path) else path
    if not os.path.isfile(full):
        console.print(f"[red]File not found: {path}[/red]")
        return

    try:
        with open(full, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(10_000)

        ext = os.path.splitext(path)[1].lstrip(".")
        lexer = {"py": "python", "js": "javascript", "ts": "typescript", "json": "json",
                 "yaml": "yaml", "yml": "yaml", "md": "markdown", "txt": "text"}.get(ext, ext or "text")

        console.print(Panel(
            Syntax(content, lexer, theme="monokai", line_numbers=True),
            title=f"[cyan]{path}[/cyan]",
            border_style="cyan",
        ))
    except Exception as e:
        console.print(f"[red]Error reading {path}: {e}[/red]")


def _resolve_path(workspace: str, pattern: str) -> list[str]:
    """Resolve a path/glob pattern to matching files."""
    # Try exact match first
    full = os.path.join(workspace, pattern)
    if os.path.isfile(full):
        return [pattern]

    # Try glob
    matches = glob.glob(os.path.join(workspace, pattern), recursive=True)
    return [os.path.relpath(m, workspace) for m in matches if os.path.isfile(m)][:10]


def _extract_at_mentions(workspace: str, text: str) -> tuple[str, list[str]]:
    """Extract @filename mentions from text. Returns (cleaned_text, file_paths)."""
    import re
    files = []
    cleaned = text

    # Match @path/to/file.ext patterns
    for match in re.finditer(r'@([\w./\-]+\.\w+)', text):
        path = match.group(1)
        full = os.path.join(workspace, path)
        if os.path.isfile(full):
            files.append(path)
            cleaned = cleaned.replace(f"@{path}", "")

    return cleaned.strip(), files


def _build_file_context(workspace: str, paths: list[str]) -> str:
    """Build a context block from attached files (same format as extension)."""
    sections = []
    for path in paths[:6]:
        full = os.path.join(workspace, path)
        try:
            with open(full, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(4000)
            sections.append(f"### {path}\n```\n{content}\n```")
        except OSError:
            pass
    if sections:
        return "Attached files:\n\n" + "\n\n".join(sections)
    return ""


# ── UI helpers ────────────────────────────────────────────────────────────────

def _print_banner() -> None:
    console.print(
        "[bold cyan]"
        "╔═══════════════════════════════════════╗\n"
        "║         NoteWeave CLI                 ║\n"
        "║   AI Research Assistant Terminal      ║\n"
        "╚═══════════════════════════════════════╝"
        "[/bold cyan]\n"
    )


def _print_help() -> None:
    t = Table.grid(padding=(0, 3))
    t.add_column(style="bold cyan")
    t.add_column(style="dim")

    t.add_row("[bold]Chat[/bold]", "")
    t.add_row("  Any message", "→ Chat with AI (HTTP + SSE streaming)")
    t.add_row("  @file.py message", "→ Attach file as context + chat")

    t.add_row("", "")
    t.add_row("[bold]Pipeline (WS)[/bold]", "")
    t.add_row("  @pipeline <topic>", "→ Full research pipeline (plan → research → code → write → review)")
    t.add_row("  @hypothesis <topic>", "→ resxiv search + deep analysis + idea generation")
    t.add_row("  @coding", "→ BFTS tree search experiments")
    t.add_row("  @draft", "→ Write paper from results")
    t.add_row("  @review", "→ E3 critic review")

    t.add_row("", "")
    t.add_row("[bold]Files[/bold]", "")
    t.add_row("  /files [pattern]", "→ List workspace files (glob)")
    t.add_row("  /read <path>", "→ Read and display a file")
    t.add_row("  /add <path>", "→ Add file to context")
    t.add_row("  /context", "→ Show attached files")
    t.add_row("  /clear", "→ Clear context + history")

    t.add_row("", "")
    t.add_row("[bold]Shell[/bold]", "")
    t.add_row("  /bash <command>", "→ Run shell command in workspace")
    t.add_row("  ! <command>", "→ Shorthand for /bash")

    t.add_row("", "")
    t.add_row("[bold]Workspace[/bold]", "")
    t.add_row("  /workspace", "→ Show current workspace path")
    t.add_row("  /workspace set <path>", "→ Change workspace")
    t.add_row("  /workspace create <name>", "→ Create new workspace in ~/noteweave_workspaces/")

    t.add_row("", "")
    t.add_row("[bold]System[/bold]", "")
    t.add_row("  /login", "→ Sign in")
    t.add_row("  /logout", "→ Sign out")
    t.add_row("  /status", "→ Server health")
    t.add_row("  /help", "→ This help")
    t.add_row("  /quit", "→ Exit")

    console.print(Panel(t, title="NoteWeave CLI", border_style="cyan", padding=(1, 2)))
