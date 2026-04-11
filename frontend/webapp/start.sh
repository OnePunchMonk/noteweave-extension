#!/usr/bin/env bash
# NoteWeave webapp launcher
#
# Usage:
#   ./start.sh --local    # dev on port 3000, API → localhost:7432
#   ./start.sh --prod     # prod on port 3001, API → localhost:7433
#
# Both can run simultaneously — separate build dirs (.next vs .next-prod), separate ports.

set -euo pipefail

cd "$(dirname "$0")"

MODE="${1:---local}"

case "$MODE" in
  --local)
    export NW_MODE=local
    export NEXT_PUBLIC_API_URL=http://localhost:7432
    echo "[local] Webapp on :3000 → API http://localhost:7432"
    exec npx next dev --port 3000
    ;;
  --prod)
    export NW_MODE=prod
    # NEXT_PUBLIC_API_URL comes from .env.production (https://api.noteweave.io)

    # Build if needed (uses .next-prod via next.config.ts)
    if [[ ! -f ".next-prod/BUILD_ID" ]]; then
      echo "[prod] Building..."
      npx next build
    fi

    echo "[prod] Webapp on :3001 → API http://localhost:7433"
    exec npx next start --port 3001
    ;;
  *)
    echo "Usage: $0 {--local|--prod}"
    exit 1
    ;;
esac
