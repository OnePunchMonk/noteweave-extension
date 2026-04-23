#!/bin/bash
# scripts/crawl_papers.sh
#
# Ingest the latest bioRxiv + medRxiv papers into papers.biorxiv / papers.medrxiv.
# Idempotent — safe to re-run. Reads cursor from papers.crawl_state.
#
# Run manually:
#   cd backend && ./scripts/crawl_papers.sh
#
# Schedule via cron (every 6 hours):
#   0 */6 * * * cd /home/yashwardhan/code/sanyam-noteweave-extension/backend && ./scripts/crawl_papers.sh >> logs/crawl.log 2>&1
#
# Or via tmux-loop (mirrors the backend's own tmux pattern):
#   tmux new-session -d -s nw-crawler -c <backend> \
#     'source .venv/bin/activate && while true; do python -m services.search.fusion.crawler; sleep 21600; done'

set -euo pipefail

cd "$(dirname "$0")/.."
source .venv/bin/activate

python -m services.search.fusion.crawler
