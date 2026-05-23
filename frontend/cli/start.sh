#!/usr/bin/env bash
# Dev launcher for the CLI. Sets up a venv, installs in editable mode,
# and runs against local backend (port 7432) or prod.
#
# Usage:
#   ./start.sh --local
#   ./start.sh --prod

set -euo pipefail
cd "$(dirname "$0")"

MODE="${1:---local}"

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet -e .

case "$MODE" in
  --local) export NOTEWEAVE_SERVER="http://localhost:7432" ;;
  --prod)  export NOTEWEAVE_SERVER="https://api.noteweave.io" ;;
  *) echo "usage: $0 --local|--prod"; exit 1 ;;
esac

exec python -m noteweave_cli "$@"
