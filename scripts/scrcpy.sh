#!/usr/bin/env bash
# Open an instance's device in scrcpy, starting its Docker container first if it is off (DESIGN 12.2).
#   scripts/scrcpy.sh [NAME] [--detach] [-- extra scrcpy arguments]
#   scripts/scrcpy.sh [NAME] --install-launcher
# It never stops the container, and an open window does not hold off a stop the web service has planned.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/common.sh
. "$ROOT/scripts/common.sh"

DETACH=0

usage() {
    cat <<EOF
Usage: scripts/scrcpy.sh [NAME] [--detach] [-- SCRCPY_ARGS...]
       scripts/scrcpy.sh [NAME] --install-launcher

Opens the device of the main instance, or of the extra instance NAME, in scrcpy. With MAA_WEBUI_CONTAINER set it
starts that container if it is off and waits until Android has booted (whatever the page's container options say),
then runs adb connect and scrcpy. Address and adb come from the instance's settings page (config.json).

  --detach            start scrcpy in its own session and return (for desktop launchers)
  --install-launcher  write maa-webui-scrcpy[-NAME].desktop to \${XDG_DATA_HOME:-~/.local/share}/applications
EOF
}

# Wait for Enter so a terminal window opened by a launcher stays until the message has been read.
pause() {
    if [[ $DETACH -eq 1 && -t 0 ]]; then
        read -r -p "Press Enter to close this window. " _ || true
    fi
}

fail() {
    printf 'error: %s\n' "$*" >&2
    pause
    exit 1
}

# One argument of a desktop entry's Exec key: quoted, with \ " ` $ escaped inside the quotes, then the string escape
# of the key file (\ -> \\, applied on top), and % doubled (field codes).
desktop_quote() {
    local value=$1
    value=${value//\\/\\\\}
    value=${value//\"/\\\"}
    value=${value//\`/\\\`}
    value=${value//\$/\\\$}
    value="\"$value\""
    value=${value//\\/\\\\}
    printf '%s' "${value//%/%%}"
}

install_launcher() {
    # The menu shows the instance's display name, MAA_WEBUI_NAME (an extra instance without one: its NAME).
    local name=$1 dir file label=${MAA_WEBUI_NAME:-}
    [[ "$ROOT" != *$'\n'* ]] || fail "the project path contains a line break"
    dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    file="$dir/maa-webui-scrcpy${name:+-$name}.desktop"
    mkdir -p "$dir"
    {
        printf '[Desktop Entry]\nType=Application\nVersion=1.0\n'
        printf 'Name=MAA WebUI scrcpy%s\n' "${label:+ (${label//\\/\\\\})}"
        printf 'Comment=Open the device of maa-webui%s in scrcpy, starting its container first\n' "${name:+ instance $name}"
        printf 'Exec=%s%s --detach\n' "$(desktop_quote "$ROOT/scripts/scrcpy.sh")" "${name:+ $name}"
        printf 'Icon=%s\n' "${ROOT//\\/\\\\}/maa_webui/static/icon.svg"
        printf 'Terminal=true\nCategories=Utility;\n'
    } >"$file.tmp"
    mv "$file.tmp" "$file"
    printf 'Wrote %s\n' "$file"
}

alive() {
    local stat
    stat=$(ps -o stat= -p "$1" 2>/dev/null) && [[ -n "$stat" && "$stat" != Z* ]]
}

main() {
    local name="" install=0 extra=() scrcpy out address adb title args=() log pid status=0
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --detach) DETACH=1 ;;
            --install-launcher) install=1 ;;
            --)
                shift
                extra=("$@")
                break
                ;;
            -h | --help)
                usage
                return 0
                ;;
            -*) fail "unknown option: $1 (scrcpy's own options go after --)" ;;
            *)
                [[ -z "$name" ]] || fail "only one instance name, not '$name' and '$1'"
                name=$1
                ;;
        esac
        shift
    done
    cd "$ROOT"
    if ! load_settings "$ROOT" "$name"; then
        pause
        exit 1
    fi
    if [[ $install -eq 1 ]]; then
        install_launcher "$name"
        return 0
    fi

    [[ -x "$ROOT/.venv/bin/python" ]] || fail "$ROOT/.venv is missing; run scripts/install.sh first"
    scrcpy=$(command -v scrcpy) || fail "scrcpy not found on PATH; install it first (for example from your distribution's packages)"
    [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]] || fail "no display: neither DISPLAY nor WAYLAND_DISPLAY is set; run it in a desktop session"

    # Progress lines go to the terminal (stderr); the address and the adb path come back on stdout.
    out=$("$ROOT/.venv/bin/python" -m maa_webui.container) || {
        pause
        exit 1
    }
    {
        IFS= read -r address
        IFS= read -r adb
    } <<<"$out"
    title=${MAA_WEBUI_NAME:-$address}
    [[ -z "$address" ]] || args+=(-s "$address")
    args+=(--no-mouse-hover --no-audio --video-bit-rate=2M --max-fps=10 "--window-title=${title:-MAA WebUI}" "${extra[@]}")
    # scrcpy uses the same adb as maa-cli, so the two never replace each other's adb server.
    export ADB="$adb"

    if [[ $DETACH -eq 0 ]]; then
        exec "$scrcpy" "${args[@]}"
    fi
    log=$(mktemp "${TMPDIR:-/tmp}/maa-webui-scrcpy.XXXXXX")
    setsid "$scrcpy" "${args[@]}" </dev/null >"$log" 2>&1 &
    pid=$!
    sleep 2
    if ! alive "$pid"; then
        wait "$pid" || status=$?
        if [[ $status -ne 0 ]]; then
            tail -n 5 "$log" >&2
            rm -f "$log"
            fail "scrcpy ended at once (exit code $status)"
        fi
    fi
    rm -f "$log"
    printf 'scrcpy started (process %s).\n' "$pid"
}

main "$@"
