# Community 12

> 26 nodes · cohesion 0.10

## Key Concepts

- **TerminalSession** (14 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **.run()** (6 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **executor.py** (5 connections) — `frontend/cli/noteweave_cli/executor.py`
- **._fallback_run()** (3 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **.send_keys()** (3 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **.start()** (3 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **.stop()** (3 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **init_terminal()** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **executor.py — Local code execution and file writing.  Uses tmux for live termina** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **Initialize tmux terminal session for live command execution.** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **Write content to a file in the workspace.** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **Execute a command — uses tmux if available, else subprocess.** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **Read a file from the workspace.** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **read_file()** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **run_code()** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **write_file()** (2 connections) — `frontend/cli/noteweave_cli/executor.py`
- **terminal.py** (2 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **terminal.py — Live terminal integration using tmux.  Instead of capturing comman** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Send raw keystrokes to the tmux session (for interactive commands).** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Regular subprocess execution when tmux isn't available.** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Manages a tmux session for live command execution.** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Start a tmux session. Returns True if successful.** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Kill the tmux session.** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **Send a command to the tmux session and capture output.          Uses a temp file** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- **.__init__()** (1 connections) — `frontend/cli/noteweave_cli/terminal.py`
- *... and 1 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `frontend/cli/noteweave_cli/executor.py`
- `frontend/cli/noteweave_cli/terminal.py`

## Audit Trail

- EXTRACTED: 56 (85%)
- INFERRED: 10 (15%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*