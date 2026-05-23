#!/usr/bin/env bash
# Build a standalone `noteweave` binary for the current host's OS/arch using
# PyInstaller. Output: dist/noteweave-{os}-{arch}/noteweave
#
# Cross-OS builds aren't supported by PyInstaller — to ship Linux + macOS,
# run this script on each platform (or in CI matrix).
#
# Usage:
#   ./build.sh                  # build for current host
#   ./build.sh --clean          # nuke build/, dist/, *.spec first

set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "--clean" ]]; then
  rm -rf build dist
fi

# Resolve OS/arch label matching what install.sh expects.
case "$(uname -s)" in
  Linux)   OS=linux ;;
  Darwin)  OS=darwin ;;
  *)       echo "unsupported OS: $(uname -s)"; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64)  ARCH=x86_64 ;;
  aarch64|arm64) ARCH=aarch64 ;;
  *)             echo "unsupported arch: $(uname -m)"; exit 1 ;;
esac

OUT_DIR="dist/noteweave-${OS}-${ARCH}"

# Make sure deps are in a clean venv (avoids pulling in random globals).
if [[ ! -d .venv-build ]]; then
  python3 -m venv .venv-build
fi
# shellcheck disable=SC1091
source .venv-build/bin/activate
pip install --quiet --upgrade pip
pip install --quiet -e .
pip install --quiet pyinstaller

pyinstaller \
  --onefile \
  --name noteweave \
  --distpath "${OUT_DIR}" \
  --workpath build \
  --specpath build \
  --noconfirm \
  --hidden-import=textual.widgets._header \
  --hidden-import=textual.widgets._footer \
  --collect-all textual \
  --collect-all rich \
  src/noteweave_cli/__main__.py

echo
echo "✓ built ${OUT_DIR}/noteweave"
file "${OUT_DIR}/noteweave"
du -h "${OUT_DIR}/noteweave"
