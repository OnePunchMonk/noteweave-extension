# NoteWeave CLI

Terminal client for running NoteWeave research pipelines from the command line.

## Architecture

![Frontend Architecture](../../docs/frontend-architecture.png)

## Overview

The CLI is a Python-based terminal client that connects to the NoteWeave backend via WebSocket. It provides the same research pipeline capabilities as the VS Code extension but in a terminal environment.

## Directory Structure

```
cli/
├── main.py          # CLI entry point, interactive workspace setup, commands
├── client.py        # NoteWeaveClient — HTTP + WebSocket client
├── auth.py          # Token-based login (paste nw_ext_* token)
├── executor.py      # Local code execution + tmux terminal integration
├── context.py       # Local file reading and context gathering
├── terminal.py      # Terminal UI helpers
├── bfts_runner.py   # BFTS experiment subprocess manager
├── __main__.py      # Python -m entry point
└── __init__.py
```

## Key Components

### NoteWeaveClient (`client.py`)

HTTP + WebSocket client that mirrors the extension's `AgentClient`:
- Connects to `/ws/{session_id}` with `nw_ext_*` token auth
- Handles the same message protocol as the extension
- Routes client-side tool calls to local execution

### Executor (`executor.py`)

Local code execution using tmux for live terminal sessions:
- `init_terminal()` — creates a tmux session for command execution
- `run_code(command)` — executes commands (tmux if available, else subprocess)
- `write_file(path, content)` — writes files to the workspace
- `read_file(path)` — reads files from the workspace

### Context (`context.py`)

Workspace scanner for gathering research context:
- `gather_workspace_context()` — scans for key files (`.noteweave/context_*.md`, plots, data)
- `read_file(path)` — reads local files with truncation
- `find_plots()` — discovers plot images in the workspace

### Auth (`auth.py`)

Token-based authentication:
- Prompts user to paste `nw_ext_*` token
- Stores token in `~/.noteweave/token`
- Verifies via `POST /auth/verify-token`

## Usage

```bash
cd frontend/cli
python main.py
```

The CLI will:
1. Check for saved token or prompt login
2. Set up interactive workspace (first run) or load saved workspace
3. Connect to backend via WebSocket
4. Accept research queries and stream agent output to the terminal

## Auth

Same token flow as the extension:
1. Generate an `nw_ext_*` token on the webapp dashboard
2. Run `noteweave login` or paste when prompted
3. Token stored in `~/.noteweave/token`
