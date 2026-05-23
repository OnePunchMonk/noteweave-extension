"""Noteweave Terminal — Textual full-screen TUI.

Layout (Hermes/Claude-Code style):

  ┌─ header ──────────────────────────────────────────────────┐
  │ noteweave 0.1.0    auto    exploration    sonnet-4-6      │
  ├─ transcript (RichLog) ────────────────────────────────────┤
  │                                                           │
  │ ... streaming agent output, tool calls, draft sections... │
  │                                                           │
  ├─ status ──────────────────────────────────────────────────┤
  │ ws: connected   workspace: ~/research/diffusion           │
  ├─ input ───────────────────────────────────────────────────┤
  │ > _                                                       │
  └───────────────────────────────────────────────────────────┘

Slash commands:
  /login  /logout  /status  /health
  /mode <ask|auto|plan>
  /model <agent> <model>     /models
  /byok
  /add <path>  /read <path>  /context  /clear-context
  /files [glob]  /workspace [path]
  /agents  /tools
  /stop  /compact  /clear  /update
  /help  /quit
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
import shlex
from collections import defaultdict
from pathlib import Path
from typing import Optional

from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, Input, Label, RichLog, Static

from . import auth, config
from .http_client import HttpClient
from .theme import NW_THEME, agent_style
from .update_check import maybe_show_update
from .ws_client import WSClient


HELP_TEXT = """\
[bold]commands[/bold]
  [nw.primary]/login[/]            paste an nw_ext_* token
  [nw.primary]/logout[/]           clear stored token
  [nw.primary]/status[/]           show login + server status
  [nw.primary]/mode <m>[/]         ask | auto | plan
  [nw.primary]/model <agent> <m>[/]  set per-agent model (e.g. /model coding claude-sonnet-4-6)
  [nw.primary]/models[/]           show current model overrides
  [nw.primary]/byok[/]             configure your own OpenAI/Anthropic/S2 keys
  [nw.primary]/add <path>[/]       attach a file to next message
  [nw.primary]/read <path>[/]      print a file
  [nw.primary]/context[/]          show attached files
  [nw.primary]/clear-context[/]    remove all attachments
  [nw.primary]/files [glob][/]     list workspace files
  [nw.primary]/workspace [path][/] show or change workspace
  [nw.primary]/agents[/]           list agents
  [nw.primary]/tools[/]            list client-side tools
  [nw.primary]/stop[/]             interrupt current pipeline
  [nw.primary]/compact[/]          ask server to summarize history
  [nw.primary]/clear[/]            clear transcript
  [nw.primary]/update[/]           check for CLI updates
  [nw.primary]/help[/]             show this
  [nw.primary]/quit[/]             exit

  type [nw.muted]@path/to/file[/] in a message to inline-attach it.
  press [nw.muted]ctrl-c[/] to stop the current pipeline; [nw.muted]ctrl-d[/] to quit.
"""

AGENTS = ["orchestrator", "scoping", "exploration", "coding", "draft", "reviewer"]


# ────────────────────────────────────────────────────────────
# Tool-approval modal (ask-mode)
# ────────────────────────────────────────────────────────────
class ApprovalScreen(ModalScreen[dict]):
    BINDINGS = [
        Binding("a", "approve", "approve"),
        Binding("d", "deny", "deny"),
        Binding("r", "remember", "approve + remember"),
        Binding("escape", "deny", "deny"),
    ]
    DEFAULT_CSS = """
    ApprovalScreen { align: center middle; }
    #approval-box {
        width: 80; padding: 1 2; border: round $primary;
        background: $surface;
    }
    """

    def __init__(self, tool: str, agent: str, args: dict, summary: str):
        super().__init__()
        self.tool = tool
        self.agent_name = agent
        self.args = args
        self.summary = summary

    def compose(self) -> ComposeResult:
        body = (
            f"[bold]{self.agent_name}[/] wants to call [nw.primary]{self.tool}[/]\n\n"
            f"{self.summary}\n\n"
            f"[nw.muted]args:[/] {json.dumps(self.args)[:300]}\n\n"
            "[bold]a[/] approve   [bold]d[/] deny   [bold]r[/] approve + remember"
        )
        yield Static(body, id="approval-box")

    def action_approve(self) -> None:
        self.dismiss({"approved": True, "remember": False})

    def action_deny(self) -> None:
        self.dismiss({"approved": False, "remember": False})

    def action_remember(self) -> None:
        self.dismiss({"approved": True, "remember": True})


# ────────────────────────────────────────────────────────────
# Main app
# ────────────────────────────────────────────────────────────
class NoteweaveApp(App):
    CSS = """
    #transcript { border: none; padding: 0 1; }
    #status-bar { dock: bottom; height: 1; background: $boost; padding: 0 1; }
    #input-bar { dock: bottom; height: 3; }
    #input { border: round $primary; }
    Header { background: $primary 20%; }
    """
    BINDINGS = [
        Binding("ctrl+c", "stop_pipeline", "stop", priority=True),
        Binding("ctrl+d", "quit", "quit"),
        Binding("ctrl+l", "clear_transcript", "clear"),
        Binding("tab", "cycle_mode", "cycle mode"),
    ]

    mode = reactive("auto")
    current_agent = reactive("orchestrator")
    ws_state = reactive("idle")
    workspace_path: str = ""

    def __init__(self, *, workspace: str, server: str, user: dict):
        super().__init__()
        self.workspace_path = workspace
        self.server = server
        self.user = user
        self.http = HttpClient(server)
        self.ws: Optional[WSClient] = None

        # Per-agent streaming buffer — appended by `stream` frames, rendered as
        # markdown when the agent yields (next agent_switch or done).
        self._stream_buf: dict[str, str] = defaultdict(str)
        # File attachments staged for the next message.
        self._context_files: list[str] = []
        # Per-agent model overrides.
        self._model_overrides: dict[str, str] = config.get("model_overrides") or {}
        # Remembered tool approvals (per-session).
        self._remembered_tools: set[str] = set()

    # ── compose ──
    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield RichLog(id="transcript", wrap=True, markup=True, highlight=True, auto_scroll=True)
        yield Static("", id="status-bar")
        yield Input(placeholder="message noteweave (or /help)", id="input")
        yield Footer()

    # ── lifecycle ──
    async def on_mount(self) -> None:
        self.title = f"noteweave {self.user.get('email') or ''}"
        self.sub_title = f"{self.mode}  ·  {self.workspace_path}"
        self._update_status_bar()

        token = auth.get_token() or ""
        sid = config.session_id_for(self.workspace_path)
        self.ws = WSClient(
            server_url=self.server,
            token=token,
            workspace=self.workspace_path,
            session_id=sid,
            on_message=self._on_ws_message,
        )
        self._log_banner()
        asyncio.create_task(self.ws.connect())
        asyncio.create_task(self._update_check_async())

        # Focus input
        self.query_one("#input", Input).focus()

    async def on_unmount(self) -> None:
        if self.ws:
            await self.ws.close()
        self.http.close()

    # ── helpers ──
    def _log(self, renderable) -> None:
        self.query_one("#transcript", RichLog).write(renderable)

    def _log_banner(self) -> None:
        plan = self.user.get("plan") or "free"
        email = self.user.get("email") or "anonymous"
        self._log(Panel.fit(
            f"[bold nw.primary]noteweave[/] · terminal\n"
            f"signed in as [nw.cream]{email}[/] · plan [nw.cream]{plan}[/]\n"
            f"workspace [nw.muted]{self.workspace_path}[/]\n\n"
            f"type [nw.primary]/help[/] for commands · [nw.primary]tab[/] to cycle mode",
            border_style="nw.primary.dark",
        ))

    def _update_status_bar(self) -> None:
        bar = self.query_one("#status-bar", Static)
        ws = self.ws_state
        ws_color = "nw.success" if ws == "connected" else ("nw.warning" if ws == "reconnecting" else "nw.muted")
        bar.update(
            f"[{ws_color}]●[/] ws:{ws}  "
            f"[bold]mode:[/]{self.mode}  "
            f"[bold]agent:[/]{self.current_agent}  "
            f"[nw.muted]{self.workspace_path}[/]"
        )

    def watch_mode(self) -> None:
        self.sub_title = f"{self.mode}  ·  {self.workspace_path}"
        self._update_status_bar()

    def watch_ws_state(self) -> None:
        self._update_status_bar()

    def watch_current_agent(self) -> None:
        self._update_status_bar()

    # ────────────────────────────────────────────────────
    # Input handling
    # ────────────────────────────────────────────────────
    @on(Input.Submitted, "#input")
    async def on_submit(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        if text.startswith("/"):
            await self._handle_slash(text)
            return
        await self._send_message(text)

    async def _handle_slash(self, line: str) -> None:
        parts = shlex.split(line)
        cmd = parts[0].lower()
        args = parts[1:]
        try:
            handler = getattr(self, f"_cmd_{cmd[1:].replace('-', '_')}")
        except AttributeError:
            self._log(f"[nw.error]unknown command:[/] {cmd}  ·  /help")
            return
        try:
            await handler(args)
        except Exception as e:
            self._log(f"[nw.error]/{cmd[1:]} failed:[/] {e}")

    # ── slash commands ──
    async def _cmd_help(self, args: list[str]) -> None:
        self._log(HELP_TEXT)

    async def _cmd_quit(self, args: list[str]) -> None:
        self.exit()

    async def _cmd_status(self, args: list[str]) -> None:
        h = self.http.health()
        self._log(f"server: {self.server}\nhealth: {h}\nuser: {self.user.get('email')} · {self.user.get('plan')}")

    async def _cmd_health(self, args: list[str]) -> None:
        await self._cmd_status(args)

    async def _cmd_logout(self, args: list[str]) -> None:
        auth.clear_token()
        self._log("[nw.warning]logged out.[/] restart to log in again.")

    async def _cmd_login(self, args: list[str]) -> None:
        self._log(
            f"open [nw.primary]{config.dashboard_url()}/dashboard/tokens[/] to generate "
            "an extension token (starts with nw_ext_), then paste it as the next message."
        )
        self._pending_login = True

    async def _cmd_mode(self, args: list[str]) -> None:
        if not args or args[0] not in ("ask", "auto", "plan"):
            self._log("[nw.error]usage:[/] /mode <ask|auto|plan>")
            return
        self.mode = args[0]
        if self.ws:
            await self.ws.send_mode_change(self.mode)
        self._log(f"[nw.success]mode → {self.mode}[/]")

    async def _cmd_model(self, args: list[str]) -> None:
        if len(args) < 2:
            self._log("[nw.error]usage:[/] /model <agent> <model>")
            return
        agent, model = args[0], " ".join(args[1:])
        self._model_overrides[agent] = model
        config.set_("model_overrides", self._model_overrides)
        self._log(f"[nw.success]{agent} → {model}[/]")

    async def _cmd_models(self, args: list[str]) -> None:
        if not self._model_overrides:
            self._log("no model overrides set. agents use server defaults.")
            return
        for a, m in self._model_overrides.items():
            self._log(f"  {a}: {m}")

    async def _cmd_byok(self, args: list[str]) -> None:
        current = self.http.get_byok() or {}
        self._log(
            f"current BYOK config: {json.dumps(current, indent=2)}\n\n"
            "send keys as: /byok set <openai|anthropic|s2> <key>\n"
            "send: /byok platform   ·   to use platform keys"
        )
        if not args:
            return
        sub = args[0]
        if sub == "platform":
            ok = self.http.set_byok({"use_platform_keys": True})
            self._log("[nw.success]✓[/] using platform keys" if ok else "[nw.error]failed[/]")
            return
        if sub == "set" and len(args) >= 3:
            provider, key = args[1], args[2]
            field = {"openai": "openai_api_key", "anthropic": "anthropic_api_key", "s2": "s2_api_key"}.get(provider)
            if not field:
                self._log(f"[nw.error]unknown provider:[/] {provider}")
                return
            ok = self.http.set_byok({"use_platform_keys": False, field: key})
            self._log(f"[nw.success]✓[/] {provider} key saved" if ok else "[nw.error]failed[/]")
            return

    async def _cmd_add(self, args: list[str]) -> None:
        if not args:
            self._log("[nw.error]usage:[/] /add <path>")
            return
        path = args[0]
        full = Path(self.workspace_path) / path if not os.path.isabs(path) else Path(path)
        if not full.exists():
            self._log(f"[nw.error]not found:[/] {full}")
            return
        self._context_files.append(str(full))
        self._log(f"[nw.success]+[/] attached {full}  ({len(self._context_files)} file(s))")

    async def _cmd_read(self, args: list[str]) -> None:
        if not args:
            self._log("[nw.error]usage:[/] /read <path>")
            return
        path = args[0]
        full = Path(self.workspace_path) / path if not os.path.isabs(path) else Path(path)
        if not full.exists():
            self._log(f"[nw.error]not found:[/] {full}")
            return
        try:
            content = full.read_text("utf-8")
        except UnicodeDecodeError:
            self._log(f"[nw.warning]binary file, skipping:[/] {full}")
            return
        self._log(Panel(content[:4000], title=str(full), border_style="nw.muted"))

    async def _cmd_context(self, args: list[str]) -> None:
        if not self._context_files:
            self._log("no attached files. use /add <path>.")
            return
        for f in self._context_files:
            self._log(f"  {f}")

    async def _cmd_clear_context(self, args: list[str]) -> None:
        self._context_files.clear()
        self._log("[nw.muted]context cleared.[/]")

    async def _cmd_files(self, args: list[str]) -> None:
        pattern = args[0] if args else "*"
        root = Path(self.workspace_path)
        matches = sorted(root.glob(pattern))
        if not matches:
            self._log(f"no files matching {pattern}")
            return
        for m in matches[:80]:
            rel = m.relative_to(root) if m.is_relative_to(root) else m
            suffix = "/" if m.is_dir() else ""
            self._log(f"  {rel}{suffix}")
        if len(matches) > 80:
            self._log(f"[nw.muted](truncated, {len(matches)} total)[/]")

    async def _cmd_workspace(self, args: list[str]) -> None:
        if not args:
            self._log(f"workspace: {self.workspace_path}")
            return
        new = os.path.abspath(os.path.expanduser(args[0]))
        if not Path(new).is_dir():
            self._log(f"[nw.error]not a directory:[/] {new}")
            return
        self.workspace_path = new
        config.set_("workspace", new)
        self._update_status_bar()
        self._log(f"[nw.success]workspace → {new}[/]")
        # The new workspace gets its own session id (extension parity).
        if self.ws:
            new_sid = config.session_id_for(new)
            await self.ws.switch_session(new_sid)

    async def _cmd_agents(self, args: list[str]) -> None:
        for a in AGENTS:
            self._log(f"  [{agent_style(a)}]{a}[/]")

    async def _cmd_tools(self, args: list[str]) -> None:
        self._log(
            "client-side tools:\n"
            "  [nw.primary]write_file[/] [nw.primary]write_file_binary[/] [nw.primary]read_file[/] "
            "[nw.primary]bash[/]/[nw.primary]run_code[/] [nw.primary]list_files[/] [nw.primary]grep_file[/]\n\n"
            "server-side tools depend on the agent (exploration: arxiv_search, paper_read, "
            "fusion_search, …) — type a research question to invoke them."
        )

    async def _cmd_stop(self, args: list[str]) -> None:
        if self.ws:
            await self.ws.send_stop()
        self._log("[nw.warning]stop sent.[/]")

    async def _cmd_compact(self, args: list[str]) -> None:
        if self.ws:
            await self.ws.send_compact()
        self._log("[nw.muted]compaction requested.[/]")

    async def _cmd_clear(self, args: list[str]) -> None:
        self.query_one("#transcript", RichLog).clear()

    async def _cmd_update(self, args: list[str]) -> None:
        info = self.http.latest_cli()
        if not info:
            self._log("[nw.muted]update check unavailable.[/]")
            return
        self._log(f"latest: {info}")

    # ────────────────────────────────────────────────────
    # Sending messages
    # ────────────────────────────────────────────────────
    async def _send_message(self, text: str) -> None:
        # token paste flow
        if getattr(self, "_pending_login", False):
            self._pending_login = False
            tok = text.strip()
            if not tok.startswith("nw_ext_"):
                self._log("[nw.error]token must start with nw_ext_[/]")
                return
            info = auth.verify_token(self.server, tok)
            if not info:
                self._log("[nw.error]token rejected by server.[/]")
                return
            auth.store_token(tok)
            self.user = info
            self._log(f"[nw.success]✓ logged in as {info.get('email')}[/]")
            return

        # Inline @-mention expansion + /add attachments
        prelude = ""
        files = list(self._context_files)
        for m in re.findall(r"@([\w./\-_~]+)", text):
            p = m if os.path.isabs(m) else os.path.join(self.workspace_path, m)
            if os.path.exists(p) and p not in files:
                files.append(p)
        for f in files[:6]:
            try:
                content = Path(f).read_text("utf-8")[:4000]
                rel = os.path.relpath(f, self.workspace_path)
                prelude += f"\n\n### {rel}\n```\n{content}\n```"
            except (OSError, UnicodeDecodeError):
                continue
        full = ("Attached files:" + prelude + "\n\n" + text) if prelude else text

        self._context_files.clear()

        # Render user turn
        self._log(Text("\nyou> ", style="bold nw.cream") + Text(text))

        if not self.ws:
            self._log("[nw.error]not connected.[/]")
            return
        await self.ws.run_pipeline(
            full,
            interject=self.ws.is_pipeline_active,
            model_overrides=self._model_overrides or None,
        )

    # ────────────────────────────────────────────────────
    # Inbound WS messages
    # ────────────────────────────────────────────────────
    async def _on_ws_message(self, msg: dict) -> None:
        t = msg.get("type")

        if t == "ws_status":
            self.ws_state = msg.get("state", "idle")
            return
        if t == "auth_expired":
            self._log("[nw.error]token expired or invalid.[/] run /login to re-authenticate.")
            auth.clear_token()
            return

        if t == "agent_switch":
            agent = msg.get("agent", "agent")
            self._flush_stream(self.current_agent)
            self.current_agent = agent
            desc = msg.get("description") or ""
            self._log(f"\n[bold {agent_style(agent)}]── {agent}[/] [nw.muted]{desc}[/]")
            return

        if t == "thought":
            self._log(f"  [nw.muted]· {msg.get('text','')[:240]}[/]")
            return

        if t == "stream":
            agent = msg.get("agent") or self.current_agent
            self._stream_buf[agent] += msg.get("text") or ""
            return

        if t == "tool_call":
            self._log(f"  [nw.info]⏵[/] [bold]{msg.get('tool')}[/] [nw.muted]{(msg.get('args') or '')[:120]}[/]")
            return

        if t == "tool_result":
            self._log(f"  [nw.success]✓[/] [nw.muted]{(msg.get('result') or '')[:300]}[/]")
            return

        if t == "draft_section":
            title = msg.get("section_title") or msg.get("section_key") or "section"
            content = msg.get("content") or ""
            self._log(Panel(Markdown(content), title=f"📝 {title}", border_style="nw.info"))
            return

        if t == "permission_request":
            await self._handle_permission_request(msg)
            return

        if t == "action" and msg.get("tool") == "ask_user":
            q = (msg.get("args") or {}).get("question") or "(no question)"
            self._log(f"[bold nw.warning]?[/] [{agent_style(msg.get('agent',''))}]{msg.get('agent','agent')}[/] asks: {q}")
            return

        if t == "user_message":
            # Echo a user_message that originated elsewhere (e.g. another client).
            self._log(Text("\nyou> ", style="bold nw.cream") + Text(msg.get("text") or ""))
            return

        if t == "chat_title":
            self.title = f"noteweave · {msg.get('title','')}"
            return

        if t == "done":
            self._flush_stream(self.current_agent)
            self._log(f"[nw.muted]── done · {msg.get('message','')}[/]\n")
            return

        if t == "error":
            self._log(f"[nw.error]error:[/] {msg.get('message')}")
            return

        if t == "quota_exceeded":
            self._log(f"[nw.error]quota exceeded:[/] {msg.get('message')}")
            return

        if t == "idle_timeout":
            self._log("[nw.muted]session idle — server closed pipeline. type a message to resume.[/]")
            return

        if t in ("restore_start", "restore_end", "session_snapshot", "reconnected"):
            return

    def _flush_stream(self, agent: str) -> None:
        buf = self._stream_buf.pop(agent, "")
        if buf.strip():
            self._log(Markdown(buf.strip()))

    async def _handle_permission_request(self, msg: dict) -> None:
        tool = msg.get("tool") or ""
        agent = msg.get("agent") or "agent"
        args = msg.get("args") or {}
        summary = msg.get("summary") or f"agent wants to call {tool}"

        # remembered approvals bypass the modal
        if tool in self._remembered_tools:
            await self.ws.send_tool_approval(approved=True, tool=tool, remember=True)
            return

        result = await self.push_screen_wait(ApprovalScreen(tool, agent, args, summary))
        if not result:
            await self.ws.send_tool_approval(approved=False, tool=tool)
            return
        if result.get("remember"):
            self._remembered_tools.add(tool)
        await self.ws.send_tool_approval(
            approved=result.get("approved", False),
            tool=tool,
            remember=result.get("remember", False),
        )

    # ────────────────────────────────────────────────────
    # Bindings
    # ────────────────────────────────────────────────────
    async def action_stop_pipeline(self) -> None:
        if self.ws and self.ws.is_pipeline_active:
            await self.ws.send_stop()
            self._log("[nw.warning]stop sent.[/]")
        else:
            self.exit()

    async def action_cycle_mode(self) -> None:
        order = ["auto", "ask", "plan"]
        nxt = order[(order.index(self.mode) + 1) % len(order)]
        self.mode = nxt
        if self.ws:
            await self.ws.send_mode_change(nxt)

    def action_clear_transcript(self) -> None:
        self.query_one("#transcript", RichLog).clear()

    # ────────────────────────────────────────────────────
    # Update check (background)
    # ────────────────────────────────────────────────────
    async def _update_check_async(self) -> None:
        msg = maybe_show_update(self.http)
        if msg:
            self._log(msg)
