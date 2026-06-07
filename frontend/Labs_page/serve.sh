#!/usr/bin/env bash
# Serve the site locally; required for reliable video playback (don't open index.html via file://)
cd "$(dirname "$0")"
echo "Open http://localhost:8765"
python3 -m http.server 8765
