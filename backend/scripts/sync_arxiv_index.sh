#!/bin/bash
# Run a one-shot incremental sync of the local arXiv index.
#
# What this does:
#   1. Calls native_search.sync (which itself calls harvest.py with --from
#      <last_harvest_date> to fetch only new arXiv papers since the last
#      run, then ingests them into ES + Qdrant).
#   2. Logs to backend/logs/arxiv_sync.log.
#
# Why a separate script: the eval_fusion_vs_native investigation showed
# fusion's hybrid mode depends on the local ES + Qdrant arxiv index.
# Without a recurring sync, the index goes stale and we miss new papers.
#
# Manual run:
#   ./backend/scripts/sync_arxiv_index.sh
#
# Scheduled (recommended — weekly via tmux loop, mirrors crawl_papers.sh):
#   tmux new-session -d -s nw-arxiv-sync -c /home/yashwardhan/code/sanyam-noteweave-extension/backend \
#     'while true; do bash scripts/sync_arxiv_index.sh; sleep 604800; done'
#
# 604800s = 7 days. Sunday 3am alignment isn't enforced — the loop just
# runs every week from when you start it. Start it on Sunday at 3am if
# alignment matters.

set -uo pipefail

REPO_ROOT="/home/yashwardhan/code/sanyam-noteweave-extension"
NATIVE_PATH="${NW_NATIVE_SEARCH_PATH:-/home/yashwardhan/code/Baseline testing}"
LOG_DIR="$REPO_ROOT/backend/logs"
LOG_FILE="$LOG_DIR/arxiv_sync.log"

mkdir -p "$LOG_DIR"

VENV_PY="$REPO_ROOT/backend/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "[sync_arxiv] missing venv python: $VENV_PY" | tee -a "$LOG_FILE"
  exit 1
fi

# Make sure docker containers are alive — ingest needs both
ES_OK="$(curl -sf -m 3 http://localhost:9200/_cluster/health 2>/dev/null || true)"
QD_OK="$(curl -sf -m 3 http://localhost:6333/collections 2>/dev/null || true)"
if [[ -z "$ES_OK" ]]; then
  echo "[sync_arxiv] ES not reachable at :9200 — attempting docker start elasticsearch" | tee -a "$LOG_FILE"
  docker start elasticsearch >>"$LOG_FILE" 2>&1 || true
  sleep 15
fi
if [[ -z "$QD_OK" ]]; then
  echo "[sync_arxiv] Qdrant not reachable at :6333 — attempting docker start qdrant" | tee -a "$LOG_FILE"
  docker start qdrant >>"$LOG_FILE" 2>&1 || true
  sleep 5
fi

ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }

{
  echo "============================================================"
  echo "[$(ts)] arXiv sync starting"
  echo "  repo:    $REPO_ROOT"
  echo "  native:  $NATIVE_PATH"
  echo "  python:  $VENV_PY"
} >>"$LOG_FILE"

cd "$NATIVE_PATH" || { echo "[$(ts)] failed to cd $NATIVE_PATH" >>"$LOG_FILE"; exit 1; }

# native_search.sync runs harvest then ingest in one shot. Without --watch
# it returns after one cycle, which is what we want for a cron-style call.
"$VENV_PY" -m native_search.sync >>"$LOG_FILE" 2>&1
RC=$?

echo "[$(ts)] arXiv sync finished rc=$RC" >>"$LOG_FILE"
exit $RC
