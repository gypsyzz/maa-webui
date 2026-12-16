#!/usr/bin/env bash
# Start maa-webui in the foreground from the project's .venv.
#   scripts/run.sh        the main instance: local.env, data/
#   scripts/run.sh NAME   the extra instance in instances/NAME: local.env, then instances/NAME/local.env (DESIGN 12.1)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
# shellcheck source=scripts/common.sh
. "$ROOT/scripts/common.sh"

load_settings "$ROOT" "${1:-}" || exit 1

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "error: $ROOT/.venv is missing; run scripts/install.sh first" >&2
    exit 1
fi

exec "$ROOT/.venv/bin/python" -m maa_webui
