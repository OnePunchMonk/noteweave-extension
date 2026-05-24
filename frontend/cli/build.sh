#!/usr/bin/env bash
# Build the noteweave-cli sdist tarball.
#
# Output: dist/noteweave_cli-<version>.tar.gz  (hatch-built sdist)
#         dist/noteweave-cli-latest.tar.gz     (stable alias for install.sh)
#
# Usage:
#   ./build.sh            # build sdist
#   ./build.sh --clean    # nuke dist/ first

set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "--clean" ]]; then
  rm -rf dist build *.egg-info
fi

# uv is already on PATH per the project venv setup; fall back to python -m build
# if not.
if command -v uv >/dev/null 2>&1; then
  uv build --sdist --out-dir dist
else
  python3 -m pip install --quiet --upgrade build
  python3 -m build --sdist --outdir dist
fi

# Stable alias the marketing site serves at /downloads/cli/noteweave-cli-latest.tar.gz
# install.sh hardcodes this URL so we don't have to bump it on each release.
LATEST=$(ls -1t dist/noteweave_cli-*.tar.gz | head -n 1)
cp -f "$LATEST" "dist/noteweave-cli-latest.tar.gz"

echo
echo "✓ built $LATEST"
du -h "$LATEST" "dist/noteweave-cli-latest.tar.gz"
