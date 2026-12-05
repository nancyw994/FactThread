#!/bin/sh
# Headless-browser check of the Integrated 1.1 UI wiring: mock server (no network, no model) + Chrome over CDP.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
PY=${PYTHON:-python3}
LOG=$(mktemp)
"$PY" "$HERE/integrated_ui_server.py" 0 >"$LOG" 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true; rm -f "$LOG"' EXIT
for _ in $(seq 1 100); do grep -q READY "$LOG" && break; sleep 0.1; done
BASE=$(sed -n 's/^READY //p' "$LOG")
[ -n "$BASE" ] || { cat "$LOG"; exit 3; }
node "$HERE/integrated_ui_chrome.mjs" "$BASE" ${SHOTS:-}
