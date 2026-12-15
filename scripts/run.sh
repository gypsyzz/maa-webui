#!/usr/bin/env bash
# Start maa-webui in the foreground: load local.env (if present) and run the app from the project's .venv.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -f "$ROOT/local.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    . "$ROOT/local.env"
    set +a
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "error: $ROOT/.venv is missing; run scripts/install.sh first" >&2
    exit 1
fi

exec "$ROOT/.venv/bin/python" -m maa_webui "$@"
