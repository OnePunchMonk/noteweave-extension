# NoteWeave VS Code Extension

AI research agent that runs a full research pipeline inside your editor — from hypothesis to paper, automated.

## Architecture

![Frontend Architecture](../../docs/frontend-architecture.png)

## Overview

The extension has two layers:

1. **Extension Host** (Node.js/TypeScript) — `SidebarProvider` + `AgentClient` + `FileSystemBridge`
2. **Webview** (vanilla JavaScript) — chat UI rendered in a sandboxed browser-like panel

The extension host manages the WebSocket connection to the backend and executes client-side tools (file read/write, bash commands, BFTS) on the user's machine. The webview renders streaming agent output.

## Directory Structure

```
extension/
├── src/
│   ├── extension.ts         # Activation, registers sidebar + commands
│   ├── SidebarProvider.ts   # Webview host, auth, message routing, terminal execution
│   └── AgentClient.ts       # WebSocket client, reconnection, client-side tool dispatch
├── media/
│   ├── main.js              # Webview UI (vanilla JS, no framework)
│   └── main.css             # Webview styles
├── package.json             # Extension manifest (commands, views, settings)
└── tsconfig.json
```

## Key Components

### SidebarProvider (Extension Host)

- Hosts the webview panel in VS Code's sidebar
- Manages auth token (stored in `context.secrets`)
- Persists session/instance IDs in `workspaceState` (survives VS Code restarts)
- Routes messages between webview and AgentClient
- Executes bash commands via a named VS Code terminal (`NoteWeave Agent`)
- Reads `@`-mentioned files (up to 6 files, 4000 chars each) and prepends to messages

### AgentClient (WebSocket Client)

- Dual transport: HTTP (health, chat SSE) + WebSocket (full pipeline)
- Aggressive reconnection backoff: 500ms -> 1s -> 2s -> 4s -> 8s (never gives up)
- Session identity via `instanceId` (stable per workspace) + `sessionId` (server-assigned)
- Dispatches client-side tools locally via `FileSystemBridge`

### Webview (media/main.js)

- Vanilla JavaScript — no React, no bundler
- Renders: streaming text, collapsible thoughts, tool call/result cards, draft sections, pipeline progress bar
- `@` file picker with keyboard navigation
- Session history saved to `localStorage` (up to 20 past sessions)
- Review panel (approve/cycle) for reviewer agent

## Client-Side Tools

These tools are requested by the backend but executed locally on the user's machine:

| Tool | Description |
|------|-------------|
| `write_file` | Write content to a file in the workspace |
| `read_file` | Read a file (with optional offset/limit) |
| `bash` | Execute a shell command, capture stdout/stderr |
| `list_files` | List files matching a glob pattern |
| `grep_file` | Search file content by regex |
| `run_code` | Run code in a subprocess |
| `run_bfts` | Launch BFTS experiment runner |
| `ask_user` | Prompt the user for input (rendered in webview) |

## Auth

1. User generates an `nw_ext_*` token on the webapp dashboard
2. On first use, extension prompts to paste the token
3. Token is verified via `POST /auth/verify-token`
4. Stored in VS Code's encrypted `context.secrets`

## WebSocket Protocol

```
ws://{serverUrl}/ws/{sessionId}?token={nw_ext_*}&last_index={n}&instance_id={inst_*}
```

Messages from server: `agent_switch`, `thought`, `stream`, `action`, `tool_call`, `tool_result`, `draft_section`, `done`, `error`, `session_snapshot`, `restore_start/end`

Messages to server: `message`, `user_answer`, `stop`, `reconnect`, `observation`, `approval`, `workspace_path`

## Development

```bash
pnpm install
pnpm run compile    # or: pnpm run watch
# Press F5 in VS Code to launch Extension Development Host
```

## Publishing

```bash
# Bump version in package.json first
vsce publish --pat "<PAT_TOKEN>"
```

PAT is from Azure DevOps -> User Settings -> Personal Access Tokens. Publisher: `noteweave`.
