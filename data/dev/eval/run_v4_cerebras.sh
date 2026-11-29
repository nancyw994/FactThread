#!/bin/bash
# Local launcher for the pre-registered fresh_set_v4 run (§3A.9g). Reads the key from file; never prints it.
cd /Users/nancywu/FactThread || exit 1
export CEREBRAS_API_KEY="$(cat ~/.factthread/cerebras_key)"
export FACTTHREAD_PROVIDER=cerebras FACTTHREAD_OPENROUTER_FALLBACK=false FACTTHREAD_ALLOW_PAID=false
export SSL_CERT_FILE="$(.venv/bin/python -c 'import certifi;print(certifi.where())')"
exec caffeinate -i .venv/bin/python -u pipeline/eval_hard.py --set fresh_set_v4 --systems iterative,iterative_coverage --run-dir "$1"
