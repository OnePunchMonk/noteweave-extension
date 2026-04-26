#!/usr/bin/env bash
# Bundles markdown-it + DOMPurify → media/vendor.bundle.js for the webview.
# main.js stays unbundled; it picks up window.markdownit / window.DOMPurify
# from the vendor bundle loaded BEFORE main.js in SidebarProvider.
set -euo pipefail
cd "$(dirname "$0")/.."

./node_modules/.bin/esbuild scripts/vendor-entry.js \
  --bundle \
  --format=iife \
  --platform=browser \
  --target=es2020 \
  --minify \
  --outfile=media/vendor.bundle.js
