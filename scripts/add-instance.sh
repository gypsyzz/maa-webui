#!/usr/bin/env bash
# Add an extra instance of maa-webui for another device (DESIGN 12.1): instances/NAME/local.env (mode 600) with its
# own port and name, its data in instances/NAME/data, and the user unit maa-webui@NAME.service, enabled and started.
# Safe to run again: an existing local.env is never changed. To remove an instance:
#   systemctl --user disable --now maa-webui@NAME.service && rm -r instances/NAME
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/common.sh
. "$ROOT/scripts/common.sh"

say() { printf '==> %s\n' "$*"; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<EOF
Usage: scripts/add-instance.sh NAME PORT [--container CONTAINER] [--no-service]

Adds an extra maa-webui instance for another device: instances/NAME/local.env with MAA_WEBUI_PORT=PORT and
MAA_WEBUI_NAME=NAME, its data in instances/NAME/data, and the user unit maa-webui@NAME.service (enabled and started
unless --no-service). Every other setting comes from the project's local.env; set the device in the instance's page.
--container: the device's Docker container (MAA_WEBUI_CONTAINER), which the instance can start before a run and stop
after it (switched on under Settings → Container); the default until one is chosen there.
NAME: letters, digits, - and _ (at most 32, starting with a letter or digit). PORT: a free port, not used by the main
instance or another one.
EOF
}

# MAA_WEBUI_PORT as a local.env file sets it (empty when it does not).
port_in() {
    (
        unset MAA_WEBUI_PORT
        set +eu
        # shellcheck disable=SC1090
        . "$1" >/dev/null 2>&1
        printf '%s' "${MAA_WEBUI_PORT:-}"
    )
}

# Nothing listens on PORT, on any address (IPv4 or IPv6).
port_free() {
    python3 - "$1" <<'PY'
import socket, sys
port = int(sys.argv[1])
for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        continue
    with sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, port))
        except OSError as exc:
            if exc.errno != 99:  # EADDRNOTAVAIL: no such address family configured
                sys.exit(1)
PY
}

install_unit() {
    local unit_dir unit service="maa-webui@$NAME.service"
    command -v systemctl >/dev/null 2>&1 || die "systemctl not found; rerun with --no-service and start it with: scripts/run.sh $NAME"
    unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    unit="$unit_dir/maa-webui@.service"
    mkdir -p "$unit_dir"
    sed -e "s|@ROOT@|$(unit_escape "$ROOT")|g" "$ROOT/systemd/maa-webui@.service.template" >"$unit.tmp"
    mv "$unit.tmp" "$unit"
    say "Wrote $unit"
    say "Running: systemctl --user daemon-reload"
    systemctl --user daemon-reload
    say "Running: systemctl --user enable $service"
    systemctl --user enable "$service"
    say "Running: systemctl --user start $service"
    systemctl --user start "$service"
    say "Service started. Status: systemctl --user status $service"
}

main() {
    local service=1 args=() container=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --no-service) service=0 ;;
            --container)
                [[ $# -ge 2 ]] || die "--container needs a container name"
                container=$2
                shift
                ;;
            --container=*) container=${1#--container=} ;;
            -h | --help)
                usage
                return 0
                ;;
            -*)
                usage >&2
                die "unknown option: $1"
                ;;
            *) args+=("$1") ;;
        esac
        shift
    done
    [[ ${#args[@]} -eq 2 ]] || {
        usage >&2
        die "expected NAME and PORT"
    }
    NAME=${args[0]}
    PORT=${args[1]}
    valid_instance_name "$NAME" || die "invalid instance name '$NAME': use letters, digits, - and _ (at most 32, starting with a letter or digit)"
    [[ "$PORT" =~ ^[0-9]{1,5}$ ]] && ((10#$PORT >= 1 && 10#$PORT <= 65535)) || die "PORT must be a number from 1 to 65535, not '$PORT'"
    PORT=$((10#$PORT))
    if [[ -n "$container" ]] && ! LC_ALL=C bash -c '[[ "$1" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]+$ ]]' _ "$container"; then
        die "invalid container name '$container': letters, digits, _ . -, starting with a letter or digit"
    fi

    local dir="$ROOT/instances/$NAME" file main_port other existing
    file="$dir/local.env"
    main_port=3001
    if [[ -f "$ROOT/local.env" ]]; then
        main_port=$(port_in "$ROOT/local.env")
        main_port=${main_port:-3001}
    fi
    [[ "$PORT" != "$main_port" ]] || die "port $PORT is the main instance's (local.env)"
    for other in "$ROOT"/instances/*/local.env; do
        [[ -f "$other" && "$other" != "$file" ]] || continue
        [[ "$(port_in "$other")" != "$PORT" ]] || die "port $PORT is already used by instance '$(basename "$(dirname "$other")")'"
    done

    if [[ -f "$file" ]]; then
        existing=$(port_in "$file")
        [[ "$existing" == "$PORT" ]] || die "instance '$NAME' already exists with port ${existing:-(none)}; edit $file to change it"
        say "instances/$NAME/local.env exists; leaving it as it is"
        [[ -z "$container" ]] || say "--container is not applied to an existing instance; set MAA_WEBUI_CONTAINER in $file"
    else
        port_free "$PORT" || die "port $PORT is in use by another program"
        local container_line="#MAA_WEBUI_CONTAINER="
        [[ -z "$container" ]] || container_line="MAA_WEBUI_CONTAINER=$container"
        mkdir -p "$dir"
        chmod 700 "$dir"
        (
            umask 077
            cat >"$file.tmp" <<EOF
# maa-webui instance $NAME (scripts/add-instance.sh). scripts/run.sh $NAME loads the project's local.env first and
# then this file. The port, allowed hosts, data folder, name, container and touch input are never taken from the
# project's file: set them here. Everything else (maa-cli, adb, resource) is shared unless set here.
MAA_WEBUI_PORT=$PORT
MAA_WEBUI_NAME=$NAME
# The device's Docker container, started before a run and stopped after it when switched on in the page; the default
# until one is chosen under Settings → Container.
$container_line
# 1: the screenshot panel can tap, swipe and press Back on the device (the page has no login).
#MAA_WEBUI_TOUCH=
#MAA_WEBUI_ALLOWED_HOSTS=
# Default: instances/$NAME/data
#MAA_WEBUI_DATA=
EOF
        )
        mv "$file.tmp" "$file"
        chmod 600 "$file"
        say "Created instances/$NAME/local.env (port $PORT)"
    fi

    if [[ $service -eq 1 ]]; then
        install_unit
    else
        say "Skipped the user service (--no-service). Start it with: scripts/run.sh $NAME"
    fi
    local host
    host=$(load_settings "$ROOT" "$NAME" >/dev/null 2>&1 && printf '%s' "${MAA_WEBUI_HOST:-127.0.0.1}")
    say "Done. Open http://${host:-127.0.0.1}:$PORT/ and set this instance's device under 设置 / Settings."
    say "A gateway (scripts/install-gateway.sh) lists it without a restart, under /${NAME,,}/."
}

main "$@"
