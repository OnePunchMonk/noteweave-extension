#!/usr/bin/env bash
# Bundles the extension HOST code (src/extension.ts and everything it imports)
# into a single CommonJS file → out/extension.js. Includes runtime deps like
# `ws` so the published .vsix doesn't need a node_modules at install time.
#
# This replaces the prior `tsc -p ./` compile step for the host side. tsc
# emitted per-file JS that still did `require('ws')` at runtime, which broke
# the marketplace build because vsce ships .vsix without dev-installed deps
# unless they're bundled.
#
# `vscode` is marked external — VS Code provides it to extensions at runtime.
set -euo pipefail
cd "$(dirname "$0")/.."

# Wipe out/ so stale per-file tsc output (if any) doesn't ride along.
rm -rf out
mkdir -p out

./node_modules/.bin/esbuild src/extension.ts \
  --bundle \
  --format=cjs \
  --platform=node \
  --target=node18 \
  --external:vscode \
  --minify \
  --outfile=out/extension.js \
  --log-level=warning
