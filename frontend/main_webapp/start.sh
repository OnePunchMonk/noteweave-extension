#!/usr/bin/env bash
# NoteWeave main_webapp (marketing site) launcher
#
# Usage:
#   ./start.sh --local    # dev on port 3006, serves working tree directly (live edits)
#   ./start.sh --prod     # prod on port 3005, serves snapshot in ./dist-prod (nginx-linked)
#
# Local mirrors every file edit instantly. Prod serves a frozen copy in dist-prod/
# that is refreshed only when this script is invoked with --prod — so source edits
# never reach the live site until you restart the prod tmux.

set -euo pipefail

cd "$(dirname "$0")"

MODE="${1:---local}"
LOCAL_PORT=3006
PROD_PORT=3005
DIST_DIR="dist-prod"

case "$MODE" in
  --local)
    # Symlink the latest VSIX into ./downloads/ so the Cursor/Windsurf
    # one-liner on the homepage resolves on :3006 too. Picks the highest
    # semver-sorted .vsix in ../extension/.
    #
    # IMPORTANT: exclude any *-dev*.vsix (built with localhost defaults for
    # internal testing). A dev .vsix in ../extension/ must never be picked
    # up here, otherwise it gets published to /downloads/noteweave-latest.vsix
    # and any user who hits the marketing site would install a broken build.
    LATEST_VSIX=$(ls -1 ../extension/noteweave-*.vsix 2>/dev/null \
                  | grep -v -- '-dev' \
                  | sort -V | tail -n 1 || true)
    if [[ -n "${LATEST_VSIX:-}" ]]; then
      mkdir -p downloads
      # serve@14 refuses symlinks for security — use a hardlink (cp -l) so
      # we don't duplicate bytes but the server still treats it as a real file.
      cp -f "$LATEST_VSIX" downloads/noteweave-latest.vsix
      echo "[local] Published $(basename "$LATEST_VSIX") -> ./downloads/noteweave-latest.vsix"
    fi

    # ── CLI installer + sdist tarball (local mirror) ──
    if [[ -f ../cli/install.sh ]]; then
      cp -f ../cli/install.sh ./install.sh
      chmod +x ./install.sh
      mkdir -p download
      cp -f ../cli/install.sh ./download/cli
      echo "[local] Published cli/install.sh -> /install.sh AND /download/cli"
    fi
    if [[ -f ../cli/dist/noteweave-cli-latest.tar.gz ]]; then
      mkdir -p downloads/cli
      cp -f ../cli/dist/noteweave-cli-latest.tar.gz downloads/cli/noteweave-cli-latest.tar.gz
      # Also publish the versioned filename so pipx logs are honest about what's installed.
      for f in ../cli/dist/noteweave_cli-*.tar.gz; do
        [[ -f "$f" ]] || continue
        cp -f "$f" "downloads/cli/$(basename "$f")"
      done
      echo "[local] Published cli sdist -> /downloads/cli/noteweave-cli-latest.tar.gz"
    fi
    echo "[local] main_webapp on :$LOCAL_PORT (live working tree)"
    exec pnpm dlx serve@14 . -l "tcp://127.0.0.1:$LOCAL_PORT" --no-clipboard
    ;;
  --prod)
    echo "[prod] Snapshotting working tree -> $DIST_DIR/"
    mkdir -p "$DIST_DIR"
    rsync -a --delete \
      --exclude="$DIST_DIR" \
      --exclude='node_modules' \
      --exclude='.git' \
      --exclude='start.sh' \
      --exclude='package.json' \
      --exclude='scripts' \
      ./ "$DIST_DIR/"

    echo "[prod] Generating AEO artifacts (.md twins, llms.txt, sitemap, robots, tokens map)"
    if [[ ! -d scripts/node_modules ]]; then
      (cd scripts && npm install --silent --no-fund --no-audit)
    fi
    node scripts/build-aeo.mjs "$DIST_DIR" "https://noteweave.io"

    # Ship the latest VSIX so the Cursor/Windsurf one-liner on the homepage
    # can `curl -sL https://noteweave.io/downloads/noteweave-latest.vsix`.
    # Picks the highest semver-sorted .vsix in ../extension/ (so we don't have
    # to hand-edit a version string every time we publish).
    #
    # IMPORTANT: exclude any *-dev*.vsix (built with localhost defaults for
    # internal testing). `sort -V` ranks `0.3.3-dev` ABOVE `0.3.3`, so without
    # this filter a stray dev VSIX would get published to prod's
    # /downloads/noteweave-latest.vsix and Cursor/Windsurf users would install
    # the broken-against-prod build. Mirrors the --local branch.
    LATEST_VSIX=$(ls -1 ../extension/noteweave-*.vsix 2>/dev/null \
                  | grep -v -- '-dev' \
                  | sort -V | tail -n 1 || true)
    if [[ -n "${LATEST_VSIX:-}" ]]; then
      mkdir -p "$DIST_DIR/downloads"
      cp "$LATEST_VSIX" "$DIST_DIR/downloads/noteweave-latest.vsix"
      echo "[prod] Published $(basename "$LATEST_VSIX") -> /downloads/noteweave-latest.vsix"
    else
      echo "[prod] WARN: no .vsix found in ../extension/ — Cursor install URL will 404"
    fi

    # ── CLI installer + sdist tarball ──
    # install.sh runs `pipx install <tarball_url>`. One artifact, runs anywhere
    # Python 3.10+ is installed. Both files served as static assets by serve@14.
    if [[ -f ../cli/install.sh ]]; then
      cp ../cli/install.sh "$DIST_DIR/install.sh"
      chmod +x "$DIST_DIR/install.sh"
      # Alias served at noteweave.io/download/cli — the URL we tell users to curl.
      # serve@14 hands back arbitrary file contents with text/plain when there's
      # no extension, which is fine for `curl … | sh`.
      mkdir -p "$DIST_DIR/download"
      cp -f ../cli/install.sh "$DIST_DIR/download/cli"
      echo "[prod] Published cli/install.sh -> /install.sh AND /download/cli"
    fi
    if [[ -f ../cli/dist/noteweave-cli-latest.tar.gz ]]; then
      mkdir -p "$DIST_DIR/downloads/cli"
      cp -f ../cli/dist/noteweave-cli-latest.tar.gz "$DIST_DIR/downloads/cli/noteweave-cli-latest.tar.gz"
      for f in ../cli/dist/noteweave_cli-*.tar.gz; do
        [[ -f "$f" ]] || continue
        cp -f "$f" "$DIST_DIR/downloads/cli/$(basename "$f")"
      done
      echo "[prod] Published cli sdist -> /downloads/cli/noteweave-cli-latest.tar.gz"
    else
      echo "[prod] WARN: ../cli/dist/noteweave-cli-latest.tar.gz missing — run frontend/cli/build.sh first"
    fi

    # Ship aeo-tokens.map to EC2 so nginx can emit X-Markdown-Tokens per .md request.
    # Soft-fail if SSH key/host isn't reachable — local prod testing still works,
    # the live site just won't have the (informational) tokens header until next deploy.
    EC2_HOST="${EC2_HOST:-ec2-user@54.211.47.215}"
    EC2_KEY="${EC2_KEY:-/home/yashwardhan/noteweave/prod/system/noteweave .pem}"
    if [[ -f "$EC2_KEY" ]]; then
      echo "[prod] Syncing aeo-tokens.map to $EC2_HOST:/etc/nginx/aeo/"
      scp -q -i "$EC2_KEY" -o StrictHostKeyChecking=no \
        "$DIST_DIR/aeo-tokens.map" "$EC2_HOST:/etc/nginx/aeo/aeo-tokens.map" \
        && ssh -q -i "$EC2_KEY" -o StrictHostKeyChecking=no "$EC2_HOST" \
            'sudo nginx -t >/dev/null 2>&1 && sudo systemctl reload nginx && echo "[prod] nginx reloaded with new tokens map"' \
        || echo "[prod] WARN: aeo-tokens.map sync failed (non-fatal)"
    else
      echo "[prod] WARN: EC2 key not found at $EC2_KEY — skipping tokens-map sync"
    fi

    echo "[prod] main_webapp on :$PROD_PORT (serving $DIST_DIR/)"
    exec pnpm dlx serve@14 "$DIST_DIR" -l "tcp://127.0.0.1:$PROD_PORT" --no-clipboard
    ;;
  *)
    echo "Usage: $0 {--local|--prod}"
    exit 1
    ;;
esac
