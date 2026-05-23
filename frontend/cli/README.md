# noteweave terminal

AI research agent — same backend as the VS Code extension, full-screen TUI in your terminal.

## install

```bash
curl -sSL https://noteweave.io/install.sh | sh
```

This drops a single binary at `~/.local/bin/noteweave`. Make sure that directory is on your `PATH`.

To uninstall: `rm ~/.local/bin/noteweave && rm -rf ~/.config/noteweave`.

## first run

```bash
noteweave
```

You'll be asked to paste an extension token starting with `nw_ext_`. Generate one at
[apps.noteweave.io/dashboard/tokens](https://apps.noteweave.io/dashboard/tokens).

## flags

```
noteweave [--workspace DIR] [--server URL] [--login] [--logout] [--debug]
```

- `--workspace` — research workspace (default: current dir, persisted).
- `--server` — point at a different backend (e.g. `http://localhost:7432`).
- `--login` — re-prompt for token and exit.
- `--logout` — clear stored token and exit.

## inside the TUI

Type a research question; the orchestrator routes to the right agent (scoping → exploration → coding → draft → reviewer). Tab cycles the permission mode (auto / ask / plan). Ctrl-C stops the current pipeline.

### slash commands

| command | what it does |
| --- | --- |
| `/help` | full command list |
| `/mode auto\|ask\|plan` | set permission mode |
| `/model <agent> <model>` | per-agent model override |
| `/byok set openai sk-…` | bring your own keys |
| `/add <path>` `/read <path>` `/context` | file attachments |
| `/files [glob]` `/workspace [path]` | navigate |
| `/stop` `/compact` `/clear` | session control |
| `/update` | check for CLI updates |

Inline `@path/to/file.py` in any message to attach it.

## development

```bash
./start.sh --local   # talks to http://localhost:7432
./start.sh --prod    # talks to api.noteweave.io
```

## building binaries

```bash
./build.sh           # builds for current host into dist/noteweave-{os}-{arch}/
```

PyInstaller can't cross-compile — run `build.sh` on each target OS (or in CI matrix). Upload to `noteweave.io/downloads/cli/{os}/{arch}/noteweave` and `install.sh` will pick the right one.

## what's not in the CLI (vs the VS Code extension)

- **BFTS** (best-first tree search experiments) — use the extension.
- **Voice input** — coming later.
- **Auto-open files in editor** — n/a; `/read <path>` instead.

Everything else (agents, modes, tool approval, model overrides, BYOK, workspace context, streaming, reconnect+replay) is wire-compatible with the extension and hits the same backend.
