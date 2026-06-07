#!/usr/bin/env bash
# Noteweave Labs site (labs.noteweave.io) launcher.
#
# Usage:
#   ./start.sh --local    # dev on port 3008, serves the working tree directly
#   ./start.sh --prod     # prod on port 3007, runs the AEO build then serves
#                         #   the working tree (reverse-tunneled to EC2 → nginx)
#
# Unlike main_webapp (which snapshots into dist-prod/), Labs serves the LIVE
# working tree in both modes. --prod additionally (re)generates the AEO Spec
# v1.0 artifacts (.md twins, llms.txt, sitemap.xml, robots.txt, aeo-tokens.map)
# in place and ships aeo-tokens.map to EC2 so nginx can emit X-Markdown-Tokens.
#
# Mirrors prod/system/start-main-webapp.sh conventions: pinned node v20, exec
# the final process so the tmux session dies with the server (watchdog-friendly).

set -euo pipefail

cd "$(dirname "$0")"

export PATH="/home/yashwardhan/.nvm/versions/node/v20.19.4/bin:$PATH"

MODE="${1:---local}"
LOCAL_PORT=3008
PROD_PORT=3007

build_aeo() {
  # build-aeo.mjs needs cheerio. node_modules is committed/copied alongside the
  # script, but install if it's somehow missing so a fresh checkout still builds.
  if [[ ! -d scripts/node_modules ]]; then
    (cd scripts && npm install --silent --no-fund --no-audit)
  fi
  echo "[labs] Generating AEO artifacts (.md twin, llms.txt, sitemap, robots, tokens map)"
  node scripts/build-aeo.mjs . "https://labs.noteweave.io"
}

case "$MODE" in
  --local)
    echo "[local] Noteweave Labs on :$LOCAL_PORT (live working tree)"
    exec pnpm dlx serve@14 . -l "tcp://127.0.0.1:$LOCAL_PORT" --no-clipboard
    ;;

  --prod)
    build_aeo

    # Ship aeo-tokens.map to EC2 so nginx can emit X-Markdown-Tokens per .md
    # request (matches main_webapp). Soft-fail if the key/host isn't reachable.
    EC2_HOST="${EC2_HOST:-ec2-user@54.211.47.215}"
    EC2_KEY="${EC2_KEY:-/home/yashwardhan/noteweave/prod/system/noteweave .pem}"
    if [[ -f "$EC2_KEY" ]]; then
      echo "[prod] Syncing aeo-tokens.map to $EC2_HOST:/etc/nginx/aeo/labs-tokens.map"
      scp -q -i "$EC2_KEY" -o StrictHostKeyChecking=no \
        aeo-tokens.map "$EC2_HOST:/etc/nginx/aeo/labs-tokens.map" \
        && ssh -q -i "$EC2_KEY" -o StrictHostKeyChecking=no "$EC2_HOST" \
            'sudo nginx -t >/dev/null 2>&1 && sudo systemctl reload nginx && echo "[prod] nginx reloaded with new labs tokens map"' \
        || echo "[prod] WARN: labs-tokens.map sync failed (non-fatal)"
    else
      echo "[prod] WARN: EC2 key not found at $EC2_KEY — skipping tokens-map sync"
    fi

    echo "[prod] Noteweave Labs on :$PROD_PORT (live working tree + AEO)"
    exec pnpm dlx serve@14 . -l "tcp://127.0.0.1:$PROD_PORT" --no-clipboard
    ;;

  *)
    echo "Usage: $0 {--local|--prod}"
    exit 1
    ;;
esac
