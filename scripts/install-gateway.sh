#!/usr/bin/env bash
# Install the maa-webui gateway (DESIGN 12.5): one address and port for all instances of this checkout. Safe to run
# again: gateway.env is created only when missing (mode 600) and never changed; the user unit is written again,
# enabled and (re)started.
#
# There is no login yet: whoever reaches the gateway's port controls every instance. Keep it on your own network.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="maa-webui-gateway.service"
# shellcheck source=scripts/common.sh
. "$ROOT/scripts/common.sh" # unit_escape

say() { printf '==> %s\n' "$*"; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<USAGE
Usage: scripts/install-gateway.sh [--no-service]

Sets up the gateway in $ROOT: gateway.env from gateway.env.example when missing, and the
user unit $SERVICE_NAME (enabled and started unless --no-service). The gateway serves the
instance selector on / and every instance under /<slug>/ (the main one: MAA_WEBUI_SLUG in
local.env, default main; an extra one: its folder name in lower case).

With the gateway, let the instances listen on 127.0.0.1 only (MAA_WEBUI_HOST in local.env).
There is no login: do not open or forward the gateway's port to the internet.

  --no-service   create gateway.env only; start the gateway with scripts/run-gateway.sh
  -h, --help     show this help
USAGE
}

# Value of a variable as gateway.env sets it (empty when unset or when there is no gateway.env).
gateway_env_value() {
    [[ -f "$ROOT/gateway.env" ]] || return 0
    (
        set +eu
        # shellcheck disable=SC1091
        . "$ROOT/gateway.env" >/dev/null 2>&1
        printf '%s' "${!1:-}"
    )
}

ensure_gateway_env() {
    if [[ -f "$ROOT/gateway.env" ]]; then
        say "gateway.env exists; leaving it as it is"
        return 0
    fi
    (
        umask 077
        cp "$ROOT/gateway.env.example" "$ROOT/gateway.env.tmp"
    )
    mv "$ROOT/gateway.env.tmp" "$ROOT/gateway.env"
    say "Created gateway.env from gateway.env.example"
}

install_service() {
    local unit_dir unit
    command -v systemctl >/dev/null 2>&1 || die "systemctl not found; rerun with --no-service and start scripts/run-gateway.sh another way"
    unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    unit="$unit_dir/$SERVICE_NAME"
    mkdir -p "$unit_dir"
    sed -e "s|@ROOT@|$(unit_escape "$ROOT")|g" "$ROOT/systemd/maa-webui-gateway.service.template" >"$unit.tmp"
    mv "$unit.tmp" "$unit"
    say "Wrote $unit"
    say "Running: systemctl --user daemon-reload"
    systemctl --user daemon-reload
    say "Running: systemctl --user enable $SERVICE_NAME"
    systemctl --user enable "$SERVICE_NAME"
    say "Running: systemctl --user restart $SERVICE_NAME"
    systemctl --user restart "$SERVICE_NAME"
    say "Service started. Status: systemctl --user status $SERVICE_NAME"
}

main() {
    local service=1 host port
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --no-service) service=0 ;;
            -h | --help)
                usage
                return 0
                ;;
            *)
                usage >&2
                die "unknown option: $1"
                ;;
        esac
        shift
    done
    [[ -x "$ROOT/.venv/bin/python" ]] || die "$ROOT/.venv is missing; run scripts/install.sh first"
    ensure_gateway_env
    if [[ $service -eq 1 ]]; then
        install_service
    else
        say "Skipped the user service (--no-service). Start the gateway with: scripts/run-gateway.sh"
    fi
    host=$(gateway_env_value MAA_WEBUI_GATEWAY_HOST)
    port=$(gateway_env_value MAA_WEBUI_GATEWAY_PORT)
    say "Done. Open http://${host:-127.0.0.1}:${port:-3000}/ (other host names: MAA_WEBUI_GATEWAY_ALLOWED_HOSTS in gateway.env)."
    say "There is no login: keep the gateway on your own network and let the instances listen on 127.0.0.1 only."
}

main "$@"
