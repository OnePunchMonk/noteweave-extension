#!/usr/bin/env bash
# Build the vendored pixel-agents webview that ships under
# `pixel-lab/dist/webview/`. The vendored project uses Node 22 (vite 8, react
# 19) while our main extension is on Node 20, so we switch with nvm here.
#
# Idempotent: skips `npm install` when node_modules already exists. Force a
# clean install with `FORCE=1 ./build-pixel-lab.sh`.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIXEL_LAB="$HERE/../pixel-lab"
WEBVIEW_UI="$PIXEL_LAB/webview-ui"

# Load nvm if present. On CI we expect Node 22 to already be active, so no-op
# silently if nvm isn't installed.
if [ -z "${NVM_DIR:-}" ]; then export NVM_DIR="$HOME/.nvm"; fi
if [ -s "$NVM_DIR/nvm.sh" ]; then
  # shellcheck disable=SC1091
  . "$NVM_DIR/nvm.sh"
  nvm use 22 >/dev/null
  # IDEs (e.g. Cursor) often prepend their own Node to PATH; that shadows nvm and
  # breaks Vite 8 / rolldown. Force the active nvm Node first.
  if [ -n "${NVM_BIN:-}" ]; then
    export PATH="$NVM_BIN:$PATH"
  fi
fi

# 1) Install + build the React webview itself.
cd "$WEBVIEW_UI"
if [ "${FORCE:-0}" = "1" ] || [ ! -d node_modules ]; then
  echo "[pixel-lab] installing webview-ui deps..."
  npm install --no-audit --no-fund
fi
echo "[pixel-lab] building webview..."
npm run build

# 2) Install bake-script deps at pixel-lab/ root (pngjs is required by
#    shared/assets/pngDecoder.ts, which lives a level above webview-ui's
#    node_modules and so can't resolve from there).
cd "$PIXEL_LAB"
if [ "${FORCE:-0}" = "1" ] || [ ! -d node_modules ]; then
  echo "[pixel-lab] installing bake-script deps..."
  npm install --no-audit --no-fund
fi

# 3) Pre-decode every PNG into pixel-array JSON so PixelLabPanel can
#    ship sprites to the webview at runtime without doing PNG decoding
#    in the extension host.
echo "[pixel-lab] baking sprite assets..."
npx tsx scripts/bake-assets.ts

echo "[pixel-lab] done — output at pixel-lab/dist/{webview,baked-assets.json}"
