#!/usr/bin/env bash
# Start the maa-webui gateway (DESIGN 12.5) in the foreground from the project's .venv: one address and port for all
# instances of this checkout. Its settings come from gateway.env (MAA_WEBUI_GATEWAY_HOST, _PORT, _ALLOWED_HOSTS).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -f "$ROOT/gateway.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    . "$ROOT/gateway.env"
    set +a
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "error: $ROOT/.venv is missing; run scripts/install.sh first" >&2
    exit 1
fi

exec "$ROOT/.venv/bin/python" -m maa_webui.gateway
