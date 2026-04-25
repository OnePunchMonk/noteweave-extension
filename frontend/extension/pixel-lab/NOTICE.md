# Pixel Lab — third-party attribution

This directory vendors the **webview UI + shared asset utilities** from
[Pixel Agents](https://github.com/pablodelucca/pixel-agents) by Pablo De
Lucca. It is licensed under the MIT License — a copy of the upstream
license lives at `LICENSE.upstream` in this directory.

## What was vendored

- `webview-ui/` — the React + Canvas pixel-art office UI (entire tree).
- `shared/assets/` — the asset-pack utilities (color, manifest parsing,
  PNG decoding helpers) that the webview imports from.

## What was NOT vendored

- `src/` (their VS Code extension entry point + transcript parser)
- `server/` (their Node hooks for Claude Code formatting)
- `e2e/`, `docs/`, `scripts/`, top-level config

We do not consume Claude Code transcripts. Instead, our own extension
code translates Noteweave WebSocket events (agent_switch, tool_call,
paper_progress, ask_user, done) into the message types this webview
expects (agentCreated, agentToolStart, agentToolDone, agentStatus, …).
That bridge lives in `frontend/extension/src/PixelLabBridge.ts`
(written by us, not vendored).

## Asset characters

The sprite characters are from
[JIK-A-4 — Metro City](https://jik-a-4.itch.io/metrocity-free-topdown-character-pack)
per the upstream README's credit; they are bundled inside the upstream
asset pack we vendored.

## Upgrading

Pixel Agents updates frequently. To pull a newer version:

1. `git clone --depth=1 https://github.com/pablodelucca/pixel-agents /tmp/px && cd /tmp/px`
2. Diff our `webview-ui/src` and `shared/assets` against `/tmp/px/{webview-ui/src,shared/assets}`.
3. Carry forward our local edits: any file we changed for embed should
   have a header comment `// noteweave-modified: <reason>` so the diff
   is greppable.
4. Bump the date below.

Last sync: 2026-04-25 (upstream commit at clone time on main).
