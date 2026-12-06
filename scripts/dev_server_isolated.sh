#!/bin/sh
# M0 isolated development server (Product Integration plan, docs/PRODUCT_INTEGRATION_PLAN.md section M0).
#
# Runs web/check_server.py from a SEPARATE checkout (default ../FactThread-dev) with:
#   * its own data/ (data/web/factthread.db, jobs, uploads, page cache are all relative to that checkout);
#   * 127.0.0.1 only (check_server.serve binds 127.0.0.1) on a dev port (default 8210; 8000/8123/8124 refused);
#   * a clean environment (env -i): HOME is a private folder inside the dev checkout, so ~/.hermes/.env and
#     ~/.factthread/* are not visible; no provider key variables; the dev checkout must have no .env;
#   * HTTP(S)_PROXY pointed at a closed local port, so the OpenAI-compatible model client cannot reach a provider
#     even if a key appeared (page fetches use curl --noproxy in pipeline/safe_fetch.py and are NOT blocked by
#     this; do not submit checks that need retrieval in dry-run mode);
#   * FACTTHREAD_ALLOW_PAID=false, FACTTHREAD_OPENROUTER_FALLBACK=false; no experimental flag is set unless
#     passed explicitly as NAME=value arguments after the port.
#
# Usage: scripts/dev_server_isolated.sh [DEV_ROOT] [PORT] [FLAG=value ...]
# Stop: kill the PID printed on start (written to DEV_ROOT/.devhome/dev_server.pid).
set -eu
PROD_ROOT=$(cd "$(dirname "$0")/.." && pwd -P)
DEV_ROOT=${1:-"$PROD_ROOT/../FactThread-dev"}
PORT=${2:-8210}
[ $# -ge 1 ] && shift
[ $# -ge 1 ] && shift
DEV_ROOT=$(cd "$DEV_ROOT" && pwd -P)
PY=${FACTTHREAD_DEV_PYTHON:-"$PROD_ROOT/.venv/bin/python"}

if [ "$DEV_ROOT" = "$PROD_ROOT" ]; then echo "refusing: DEV_ROOT is the production checkout" >&2; exit 2; fi
case "$PORT" in 8000|8123|8124) echo "refusing: port $PORT belongs to an existing service" >&2; exit 2;; esac
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then echo "refusing: port $PORT is in use" >&2; exit 2; fi
if [ -e "$DEV_ROOT/.env" ]; then echo "refusing: $DEV_ROOT/.env exists (dev must not see provider keys)" >&2; exit 2; fi
[ -f "$DEV_ROOT/web/check_server.py" ] || { echo "no web/check_server.py in $DEV_ROOT" >&2; exit 2; }

DEVHOME="$DEV_ROOT/.devhome"
mkdir -p "$DEVHOME"
cd "$DEV_ROOT"
EXTRA=""
for kv in "$@"; do
  case "$kv" in FACTTHREAD_*=*) EXTRA="$EXTRA $kv";; *) echo "ignored (only FACTTHREAD_* flags): $kv" >&2;; esac
done
# shellcheck disable=SC2086
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin HOME="$DEVHOME" LANG=en_US.UTF-8 \
  PYTHONDONTWRITEBYTECODE=1 \
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 ALL_PROXY=http://127.0.0.1:9 \
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 all_proxy=http://127.0.0.1:9 \
  NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
  FACTTHREAD_ALLOW_PAID=false FACTTHREAD_OPENROUTER_FALLBACK=false FACTTHREAD_PROVIDER=cerebras \
  FACTTHREAD_DEV_ENV=m0-isolated $EXTRA \
  "$PY" -u web/check_server.py --port "$PORT" >"$DEVHOME/dev_server.log" 2>&1 &
PID=$!
echo "$PID" >"$DEVHOME/dev_server.pid"
echo "dev server PID $PID on http://127.0.0.1:$PORT (root $DEV_ROOT, log $DEVHOME/dev_server.log)"
