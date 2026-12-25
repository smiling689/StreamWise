#!/usr/bin/env bash
# Render streamwise-poster-v2.html to an A0 PDF and a PNG preview.
# Needs Chrome/Chromium (set CHROME=/path/to/chrome if it is not on PATH) and pdftoppm.
set -euo pipefail
cd "$(dirname "$0")"
name=streamwise-poster-v2
chrome="${CHROME:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || true)}"
[[ -x "$chrome" ]] || { echo "Chrome/Chromium not found; set CHROME=/path/to/chrome" >&2; exit 1; }
"$chrome" --headless --no-sandbox --disable-gpu --allow-file-access-from-files \
  --no-pdf-header-footer --virtual-time-budget=5000 \
  --print-to-pdf="$name.pdf" "file://$PWD/$name.html"
pdftoppm -r 60 -png -singlefile "$name.pdf" "$name-preview"
