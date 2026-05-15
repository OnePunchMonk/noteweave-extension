# Noteweave

AI research agent that runs inside your editor — from literature search to experimental plan, automated.

## Getting Started

1. Sign up at [noteweave.io](https://noteweave.io)
2. Go to **Dashboard > Extension Tokens > + New** to generate a token
3. Open VS Code, find the Noteweave sidebar
4. Paste your `nw_ext_*` token when prompted
5. Start researching

## What it does

- Search papers (Semantic Scholar, arXiv)
- Download and analyze papers with deep E3 review
- Find datasets (Hugging Face, Kaggle)
- Build experimental plans and research briefs

All from a single chat interface in your editor.

## Requirements

- VS Code 1.85+
- A Noteweave account with an active token

---

## Architecture (for contributors)

![Extension Architecture](../../docs/extension-architecture.png)

The extension has two isolated JS contexts that talk via `postMessage`:

- **Host (`src/*.ts`, Node)** — owns the WebSocket to the backend (`AgentClient.ts`), the workspace bridge (`FileSystemBridge`), the BFTS runner, and the Pixel Lab panel. Token lives in `vscode.SecretStorage`.
- **Webview (`media/main.js`, ~4200 LOC vanilla JS)** — chat UI, slash menu, paper tray, mode/agent picker, streaming markdown + LaTeX rendering. Has no Node access; everything reaches the filesystem and network through the host.

The middle panel in the diagram lists the actual `postMessage` types crossing the boundary in each direction. The host forwards backend events (`agent_switch`, `stream`, `permission_request`, `paper_progress`, etc.) into the webview, and webview UI events (`userMessage`, `stop_pipeline`, `permission_decision`) back to the backend over the WS.

See [`docs/frontend-architecture.png`](../../docs/frontend-architecture.png) for how the extension and webapp share state via the `nw_ext_*` token, and [`backend/README.md`](../../backend/README.md) for what happens on the server side after a WS message arrives.

## Directory Structure

```
extension/
├── src/
│   ├── extension.ts         # activate() — registers sidebar provider + commands
│   ├── SidebarProvider.ts   # webview lifecycle, login flow, command routing
│   ├── AgentClient.ts       # ReconnectingWSClient — owns the WS, replays msg_buffer
│   ├── FileSystemBridge.ts  # workspace read/write/list (host side of client tools)
│   ├── BftsRunner.ts        # best-first tree search runner
│   ├── PixelLabBridge.ts    # ML model server bridge
│   ├── PixelLabPanel.ts     # separate webview for the Pixel Lab dashboard
│   └── analytics.ts         # umami event tracking
├── media/
│   ├── main.js              # webview UI (chat, slash menu, streaming, etc.)
│   ├── style.css            # webview styles
│   └── katex/               # LaTeX rendering
├── package.json
└── tsconfig.json
```

## Publishing

```bash
# 1. Bump version in package.json
# 2. Package + publish
vsce publish --pat "<AZURE_DEVOPS_PAT>"
```

The PAT is from Azure DevOps → User Settings → Personal Access Tokens (scope: **Marketplace > Manage**, organization: **All accessible organizations**). Publisher: `noteweave`.
