#!/usr/bin/env bash
# Install maa-webui (DESIGN section 12). Safe to run again: every step checks what is already there.
#
# On a terminal, a new installation asks first (DESIGN 12.6, python -m maa_webui.setup): language, one user or several,
# each user's device, the game version, who may open the page, linger. Nothing is written before the one confirmation;
# the answers are written after step 5, the services of every user (and the gateway) installed in step 6, and a
# readiness check ends it. An existing installation is never asked (--setup does), nor without a terminal or with --yes.
#
#   1. create .venv and install requirements.txt
#   2. find maa-cli (MAA_WEBUI_MAA_BIN from local.env, data/bin/maa, `maa` on PATH), else download the latest
#      release for this CPU from GitHub, verify its SHA-256 against the release API digest, unpack to data/bin/maa.
#      A maa-cli found on PATH is written to local.env as MAA_WEBUI_MAA_BIN (once local.env exists), because a
#      systemd user service usually has a shorter PATH than a login shell.
#   3. run `maa install` when MaaCore is not installed
#   4. create local.env from local.env.example when missing
#   5. build the preloaded hook of 合成数量, 库存合成 and the wait for the game's server (native/*.c) into data/lib
#      with `$CC` or `cc`; without a compiler the first two are refused at run time and runs go without the wait, so
#      this step never fails the install
#   6. unless --no-service: install the user systemd unit, reload, enable and (re)start it
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="MaaAssistantArknights/maa-cli"
SERVICE_NAME="maa-webui.service"
PYTHON="$ROOT/.venv/bin/python"
WORK=""
PLAN_DIR=""
MAA=""
MAA_FROM_PATH=""

# shellcheck source=scripts/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"  # unit_escape

say() { printf '==> %s\n' "$*"; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}
cleanup() {
    if [[ -n "$WORK" ]]; then rm -rf "$WORK"; fi
    if [[ -n "$PLAN_DIR" ]]; then rm -rf "$PLAN_DIR"; fi
}
trap cleanup EXIT

usage() {
    cat <<EOF
Usage: scripts/install.sh [--setup | --yes | --check] [--no-service]

Sets up maa-webui (Linux only) in $ROOT: .venv, maa-cli, MaaCore, local.env, the 合成数量 hook (needs a C
compiler, \$CC or cc; optional) and a user systemd service.

On a terminal, a new installation first asks a few questions (language, one user or several,
each user's device, the game version, who may open the page) and ends with a readiness check.
Without a terminal, or with --yes, it asks nothing and installs one instance for a device at
127.0.0.1:5555. An existing installation is never asked or changed unless --setup is given.

maa-cli is taken from MAA_WEBUI_MAA_BIN in local.env, else data/bin/maa, else \`maa\` on PATH,
else the latest release is downloaded to data/bin/maa. When it comes from PATH, its absolute
path is added to local.env as MAA_WEBUI_MAA_BIN, because the systemd user service usually runs
with a shorter PATH than your login shell. An existing MAA_WEBUI_MAA_BIN line is never changed.

  --setup        ask the questions on an existing installation too; its current values are
                 the defaults, the summary shows what changes, nothing is deleted
  --yes          ask nothing, as without a terminal
  --check        only check whether every user is ready; asks nothing, changes nothing
  --no-service   do not install or start the user systemd services
  -h, --help     show this help
EOF
}

# Value of a variable as local.env sets it (empty when unset or when there is no local.env).
local_env_value() {
    local key=$1
    [[ -f "$ROOT/local.env" ]] || return 0
    (
        set -a
        # shellcheck disable=SC1091
        . "$ROOT/local.env" >/dev/null 2>&1
        set +a
        printf '%s' "${!key:-}"
    )
}

data_dir() {
    local dir
    dir=$(local_env_value MAA_WEBUI_DATA)
    dir=${dir:-data}
    [[ "$dir" == /* ]] || dir="$ROOT/$dir"
    printf '%s' "$dir"
}

# An installation exists: local.env, the main instance's config.json or an extra instance.
is_installed() {
    local file
    [[ -f "$ROOT/local.env" || -f "$(data_dir)/config.json" ]] && return 0
    for file in "$ROOT"/instances/*/local.env; do
        [[ -f "$file" ]] && return 0
    done
    return 1
}

# python -m maa_webui.setup COMMAND ... from the project (DESIGN 12.6).
setup_py() {
    (cd "$ROOT" && "$PYTHON" -m maa_webui.setup "$@" --root "$ROOT")
}

# Step 1 -------------------------------------------------------------------------

setup_venv() {
    if [[ -x "$PYTHON" ]]; then
        say "Python environment exists: .venv"
    else
        command -v python3 >/dev/null 2>&1 || die "python3 not found"
        python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 3.11 or newer is required ($(python3 --version 2>&1))"
        say "Creating the Python environment: python3 -m venv .venv"
        python3 -m venv "$ROOT/.venv"
    fi
    say "Installing requirements.txt into .venv"
    "$PYTHON" -m pip install --quiet --disable-pip-version-check -r "$ROOT/requirements.txt"
}

# Step 2 -------------------------------------------------------------------------

release_target() {
    local arch
    case "$(uname -m)" in
        x86_64 | amd64) arch="x86_64" ;;
        aarch64 | arm64) arch="aarch64" ;;
        *) die "no maa-cli release for CPU $(uname -m)" ;;
    esac
    printf '%s-unknown-linux-gnu' "$arch"
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        die "neither sha256sum nor shasum found; cannot verify the download"
    fi
}

# Download the latest maa-cli release for this machine and install its `maa` binary as $1.
download_maa_cli() {
    local dest=$1 target release name url digest actual binary
    command -v curl >/dev/null 2>&1 || die "curl is needed to download maa-cli"
    command -v tar >/dev/null 2>&1 || die "tar is needed to unpack maa-cli"
    [[ -x "$PYTHON" ]] || die ".venv is missing; it is needed to read the release information"
    target=$(release_target)
    WORK=$(mktemp -d)
    release="$WORK/release.json"
    say "Looking up the latest maa-cli release for $target: https://api.github.com/repos/$REPO/releases/latest"
    curl -fsSL --retry 3 -H "Accept: application/vnd.github+json" -o "$release" "https://api.github.com/repos/$REPO/releases/latest" || die "cannot reach the GitHub release API"
    {
        read -r name
        read -r url
        read -r digest
    } < <("$PYTHON" -I - "$release" "$target" <<'PY'
import json
import sys

release = json.load(open(sys.argv[1], encoding="utf-8"))
target = sys.argv[2]
for asset in release.get("assets", []):
    name = asset.get("name", "")
    if name.startswith("maa_cli-") and name.endswith(f"-{target}.tar.gz"):
        digest = asset.get("digest") or ""
        if not digest.startswith("sha256:"):
            sys.exit(f"release asset {name} has no SHA-256 digest")
        print(name, asset["browser_download_url"], digest.removeprefix("sha256:"), sep="\n")
        break
else:
    sys.exit(f"no {target} archive in release {release.get('tag_name')}")
PY
    ) || die "cannot find a maa-cli archive for $target"
    [[ -n "$name" && -n "$url" && -n "$digest" ]] || die "incomplete release information"
    mkdir "$WORK/download" "$WORK/unpack"
    say "Downloading $url"
    curl -fL --retry 3 --progress-bar -o "$WORK/download/$name" "$url" || die "download failed"
    actual=$(sha256_of "$WORK/download/$name")
    [[ "$actual" == "$digest" ]] || die "SHA-256 mismatch for $name: expected $digest, got $actual"
    say "SHA-256 verified: $actual"
    tar -xzf "$WORK/download/$name" -C "$WORK/unpack" || die "cannot unpack $name"
    binary=$(find "$WORK/unpack" -type f -name maa -print -quit)
    [[ -n "$binary" ]] || die "$name does not contain a maa binary"
    mkdir -p "$(dirname "$dest")"
    install -m 755 "$binary" "$dest"
    say "Installed maa-cli: $dest"
    rm -rf "$WORK"
    WORK=""
}

find_maa() {
    local configured data
    configured=$(local_env_value MAA_WEBUI_MAA_BIN)
    data=$(data_dir)
    if [[ -n "$configured" ]]; then
        MAA=$(command -v "$configured" 2>/dev/null) || die "MAA_WEBUI_MAA_BIN=$configured (local.env) is not an executable"
        say "Using maa-cli from local.env: $MAA"
    elif [[ -x "$data/bin/maa" ]]; then
        MAA="$data/bin/maa"
        say "Using maa-cli downloaded earlier: $MAA"
    elif command -v maa >/dev/null 2>&1; then
        MAA=$(command -v maa)
        [[ "$MAA" == /* ]] || MAA="$PWD/$MAA"
        MAA_FROM_PATH="$MAA"
        say "Using maa-cli on PATH: $MAA"
    else
        say "maa-cli not found; downloading it"
        download_maa_cli "$data/bin/maa"
        MAA="$data/bin/maa"
    fi
}

# Step 3 -------------------------------------------------------------------------

ensure_core() {
    local data library
    data=$(data_dir)
    mkdir -p "$data/maa" "$data/state"
    if library=$(MAA_CONFIG_DIR="$data/maa" MAA_STATE_DIR="$data/state" "$MAA" dir library 2>/dev/null); then
        say "MaaCore is installed: $library"
    else
        say "MaaCore not found; running: maa install"
        MAA_CONFIG_DIR="$data/maa" MAA_STATE_DIR="$data/state" "$MAA" install
    fi
}

# Step 4 -------------------------------------------------------------------------

ensure_local_env() {
    if [[ -f "$ROOT/local.env" ]]; then
        say "local.env exists; leaving it as it is"
    elif [[ -n "$PLAN_DIR" ]]; then
        (
            umask 077
            cp "$ROOT/local.env.example" "$ROOT/local.env"
        )
        say "Created local.env from local.env.example"
    else
        cp "$ROOT/local.env.example" "$ROOT/local.env"
        say "Created local.env from local.env.example"
    fi
}

# Pin a maa-cli found on PATH in local.env: the user service may not see the same PATH.
# Appends once; an uncommented MAA_WEBUI_MAA_BIN line (even an empty one) is left alone.
record_maa_path() {
    [[ -n "$MAA_FROM_PATH" ]] || return 0
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?MAA_WEBUI_MAA_BIN=' "$ROOT/local.env"; then
        say "local.env already has a MAA_WEBUI_MAA_BIN line; leaving it as it is"
        return 0
    fi
    {
        printf '\n# Added by scripts/install.sh: maa-cli found on PATH (the user service may have a shorter PATH).\n'
        printf 'MAA_WEBUI_MAA_BIN=%q\n' "$MAA_FROM_PATH"
    } >>"$ROOT/local.env"
    say "Added MAA_WEBUI_MAA_BIN=$MAA_FROM_PATH to local.env"
}

# Step 5 -------------------------------------------------------------------------

# The preloaded hook behind 合成数量 (number to craft) of 缺口材料合成, 库存合成 and the wait for the game's server, built by
# the app's own build function. Not an install error when it cannot be built: the app refuses the crafting options, runs
# go without the wait, and the app builds it again on demand.
build_hook() {
    local data cc
    data=$(data_dir)
    cc=${CC:-$(local_env_value CC)}
    cc=${cc:-cc}
    if ! command -v "${cc%% *}" >/dev/null 2>&1; then
        say "No C compiler ($cc): 合成数量 (number to craft) and 库存合成 stay unavailable, and runs go without the wait for the game's server, until one is installed; everything else works"
        return 0
    fi
    if (cd "$ROOT" && MAA_WEBUI_DATA="$data" CC="$cc" "$PYTHON" -m maa_webui.synthesis); then
        say "Built the 合成数量 hook"
    else
        say "The 合成数量 hook was not built (see above); 合成数量 and 库存合成 are unavailable and runs go without the wait for the game's server"
    fi
}

# Step 6 -------------------------------------------------------------------------

install_service() {
    local unit_dir unit root_escaped
    command -v systemctl >/dev/null 2>&1 || die "systemctl not found; rerun with --no-service and start scripts/run.sh another way"
    unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    unit="$unit_dir/$SERVICE_NAME"
    root_escaped=$(unit_escape "$ROOT")
    mkdir -p "$unit_dir"
    sed -e "s|@ROOT@|$root_escaped|g" "$ROOT/systemd/maa-webui.service.template" >"$unit.tmp"
    mv "$unit.tmp" "$unit"
    say "Wrote $unit"
    say "Running: systemctl --user daemon-reload"
    systemctl --user daemon-reload
    say "Running: systemctl --user enable $SERVICE_NAME"
    systemctl --user enable "$SERVICE_NAME"
    say "Running: systemctl --user restart $SERVICE_NAME"
    systemctl --user restart "$SERVICE_NAME"
    say "Service started. Status: systemctl --user status $SERVICE_NAME"
    # After the questions, linger was asked about already.
    [[ -n "$PLAN_DIR" ]] || say "To keep it running while you are logged out: loginctl enable-linger \"\$USER\""
}

main() {
    local service=1 mode=auto check=0 setup_args=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --no-service) service=0 ;;
            --setup)
                [[ $mode != plain ]] || die "--setup and --yes do not go together"
                mode=setup
                ;;
            --yes | -y)
                [[ $mode != setup ]] || die "--setup and --yes do not go together"
                mode=plain
                ;;
            --check) check=1 ;;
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

    [[ "$(uname -s)" == Linux ]] || die "maa-webui runs on Linux only, and this is $(uname -s). Other computers can open its page in a browser; Windows and macOS have the official MAA clients."

    [[ $service -eq 1 ]] || setup_args+=(--no-service)
    if [[ $check -eq 1 ]]; then
        [[ -x "$PYTHON" ]] || die ".venv is missing; run scripts/install.sh first"
        setup_py check ${setup_args[@]+"${setup_args[@]}"}
        return
    fi

    say "Step 1/6: Python environment"
    setup_venv
    if [[ $mode != plain && -t 0 && -t 1 ]]; then
        if [[ $mode == setup ]] && is_installed; then
            setup_args+=(--setup)
        elif is_installed; then
            say "maa-webui is installed already, so nothing is asked; scripts/install.sh --setup asks the questions"
            mode=plain
        fi
    elif [[ $mode == setup ]]; then
        die "--setup asks questions and needs a terminal"
    else
        mode=plain
    fi
    if [[ $mode != plain ]]; then
        PLAN_DIR=$(mktemp -d)
        setup_py ask --plan "$PLAN_DIR/plan.json" ${setup_args[@]+"${setup_args[@]}"} || exit 1
    fi
    say "Step 2/6: maa-cli"
    find_maa
    say "Step 3/6: MaaCore"
    ensure_core
    say "Step 4/6: local.env"
    ensure_local_env
    record_maa_path
    say "Step 5/6: 合成数量 hook"
    build_hook
    if [[ -n "$PLAN_DIR" ]]; then
        say "Writing the answers"
        setup_py apply --plan "$PLAN_DIR/plan.json" ${setup_args[@]+"${setup_args[@]}"} || die "the answers could not all be written (see above); run scripts/install.sh --setup to try again"
    fi
    if [[ $service -eq 1 ]]; then
        say "Step 6/6: user service"
        install_service
    else
        say "Step 6/6: skipped (--no-service). Start the app with: scripts/run.sh"
    fi
    if [[ -n "$PLAN_DIR" ]]; then
        say "Checking that everything is ready"
        setup_py check --plan "$PLAN_DIR/plan.json" --wait "${MAA_WEBUI_SETUP_WAIT:-30}" ${setup_args[@]+"${setup_args[@]}"} || true
        return 0
    fi
    say "Done. Open http://$(local_env_value MAA_WEBUI_HOST | sed 's/^$/127.0.0.1/'):$(local_env_value MAA_WEBUI_PORT | sed 's/^$/3001/')/"
}

# Run only when executed, so the functions can be sourced (e.g. to test the download step on its own).
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
