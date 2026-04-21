#!/usr/bin/env bash
# start.sh — clean compile, then launch VS Code with the NoteWeave extension
# loaded in an Extension Development Host.
#
# Usage:
#   ./start.sh              # opens the dev host with a scratch workspace
#   ./start.sh <folder>     # opens the dev host on <folder>
#   ./start.sh --no-clean   # skip rm -rf out/ before compile
set -euo pipefail

cd "$(dirname "$0")"

CLEAN=1
TARGET=""
for arg in "$@"; do
  case "$arg" in
    --no-clean) CLEAN=0 ;;
    *) TARGET="$arg" ;;
  esac
done

if [[ "$CLEAN" -eq 1 ]]; then
  echo "[start] cleaning out/"
  rm -rf out/
fi

echo "[start] pnpm run compile"
pnpm run compile

EXT_DIR="$(pwd)"
echo "[start] launching VS Code dev host"
if [[ -n "$TARGET" ]]; then
  exec code --extensionDevelopmentPath="$EXT_DIR" "$TARGET"
else
  exec code --extensionDevelopmentPath="$EXT_DIR"
fi
