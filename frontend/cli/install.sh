#!/usr/bin/env bash
# Noteweave terminal installer.
#
# Usage:
#   curl -sSL https://noteweave.io/install.sh | sh
#
# What it does:
#   1. Detects OS/arch (Linux x86_64, Linux aarch64, macOS arm64, macOS x86_64).
#   2. Downloads the matching binary from noteweave.io/downloads/cli/{os}/{arch}/noteweave
#      (a stable alias pointing at the latest release).
#   3. Drops it in $NOTEWEAVE_INSTALL_DIR (default ~/.local/bin).
#   4. Reminds the user to make sure that dir is on PATH.
#
# Re-run any time to upgrade.

set -eu

NW_BASE_URL="${NW_BASE_URL:-https://noteweave.io}"
INSTALL_DIR="${NOTEWEAVE_INSTALL_DIR:-$HOME/.local/bin}"

# ── detect ──
case "$(uname -s)" in
  Linux)  OS=linux ;;
  Darwin) OS=darwin ;;
  *) echo "noteweave: unsupported OS $(uname -s). file an issue at https://noteweave.io"; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64)  ARCH=x86_64 ;;
  aarch64|arm64) ARCH=aarch64 ;;
  *) echo "noteweave: unsupported arch $(uname -m)"; exit 1 ;;
esac

URL="${NW_BASE_URL}/downloads/cli/${OS}/${ARCH}/noteweave"
TMP="$(mktemp -t noteweave.XXXXXX)"

echo "noteweave: downloading ${OS}/${ARCH} binary…"
if command -v curl >/dev/null 2>&1; then
  curl -fSL --progress-bar "$URL" -o "$TMP"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$TMP" "$URL"
else
  echo "noteweave: need curl or wget"; exit 1
fi

mkdir -p "$INSTALL_DIR"
mv "$TMP" "$INSTALL_DIR/noteweave"
chmod +x "$INSTALL_DIR/noteweave"

echo
echo "✓ installed noteweave → $INSTALL_DIR/noteweave"

case ":$PATH:" in
  *":$INSTALL_DIR:"*) ;;
  *)
    echo
    echo "  $INSTALL_DIR is not on your PATH. add this to your shell config:"
    echo "    export PATH=\"$INSTALL_DIR:\$PATH\""
    ;;
esac

echo
echo "  run \`noteweave\` to start. on first run you'll paste an nw_ext_ token from"
echo "  https://apps.noteweave.io/dashboard/tokens"
