#!/bin/bash
set -euo pipefail

chrome="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
if [ ! -x "$chrome" ]; then
    chrome="$HOME/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
fi
if [ ! -x "$chrome" ]; then
    printf '%s\n' 'Google Chrome не найден в папке «Программы».'
    exit 1
fi

exec "$chrome" --remote-debugging-port=9222 \
    --user-data-dir="$HOME/GISOGD_Chrome_Profile" \
    --no-first-run --no-default-browser-check
