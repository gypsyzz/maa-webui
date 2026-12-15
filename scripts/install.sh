#!/usr/bin/env bash
# Install maa-webui (DESIGN section 12). Safe to run again: every step checks what is already there.
#
#   1. create .venv and install requirements.txt
#   2. find maa-cli (MAA_WEBUI_MAA_BIN from local.env, data/bin/maa, `maa` on PATH), else download the latest
#      release for this CPU from GitHub, verify its SHA-256 against the release API digest, unpack to data/bin/maa.
#      A maa-cli found on PATH is written to local.env as MAA_WEBUI_MAA_BIN (once local.env exists), because a
#      systemd user service usually has a shorter PATH than a login shell.
#   3. run `maa install` when MaaCore is not installed
#   4. create local.env from local.env.example when missing
#   5. build the 合成数量 hook (native/synthesis_count.c) into data/lib with `$CC` or `cc`; without a compiler the
#      option is refused at run time and everything else works, so this step never fails the install
#   6. unless --no-service: install the user systemd unit, reload, enable and (re)start it
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="MaaAssistantArknights/maa-cli"
SERVICE_NAME="maa-webui.service"
PYTHON="$ROOT/.venv/bin/python"
WORK=""
MAA=""
MAA_FROM_PATH=""

say() { printf '==> %s\n' "$*"; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}
cleanup() { if [[ -n "$WORK" ]]; then rm -rf "$WORK"; fi; }
trap cleanup EXIT

usage() {
    cat <<EOF
Usage: scripts/install.sh [--no-service]

Sets up maa-webui in $ROOT: .venv, maa-cli, MaaCore, local.env, the 合成数量 hook (needs a C
compiler, \$CC or cc; optional) and a user systemd service.

maa-cli is taken from MAA_WEBUI_MAA_BIN in local.env, else data/bin/maa, else \`maa\` on PATH,
else the latest release is downloaded to data/bin/maa. When it comes from PATH, its absolute
path is added to local.env as MAA_WEBUI_MAA_BIN, because the systemd user service usually runs
with a shorter PATH than your login shell. An existing MAA_WEBUI_MAA_BIN line is never changed.

  --no-service   do not install or start the user systemd service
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
    local os arch
    case "$(uname -s)" in
        Linux) os="unknown-linux-gnu" ;;
        Darwin) os="apple-darwin" ;;
        *) die "no maa-cli release for $(uname -s)" ;;
    esac
    case "$(uname -m)" in
        x86_64 | amd64) arch="x86_64" ;;
        aarch64 | arm64) arch="aarch64" ;;
        *) die "no maa-cli release for CPU $(uname -m)" ;;
    esac
    printf '%s-%s' "$arch" "$os"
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

# The preloaded hook behind 合成数量 (number to craft) of 缺口材料合成, built by the app's own build function.
# Not an install error when it cannot be built: the app refuses only that option, and builds it again on demand.
build_hook() {
    local data cc
    data=$(data_dir)
    cc=${CC:-$(local_env_value CC)}
    cc=${cc:-cc}
    if ! command -v "${cc%% *}" >/dev/null 2>&1; then
        say "No C compiler ($cc): 合成数量 (number to craft) of 缺口材料合成 stays unavailable until one is installed; everything else works"
        return 0
    fi
    if (cd "$ROOT" && MAA_WEBUI_DATA="$data" CC="$cc" "$PYTHON" -m maa_webui.synthesis); then
        say "Built the 合成数量 hook"
    else
        say "The 合成数量 hook was not built (see above); only that option is unavailable"
    fi
}

# Step 6 -------------------------------------------------------------------------

# Escape a value for the replacement side of sed s|..|..| and for systemd (% starts a specifier).
unit_escape() {
    local value=${1//%/%%}
    value=${value//\\/\\\\}
    value=${value//&/\\&}
    value=${value//|/\\|}
    printf '%s' "$value"
}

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
    say "To keep it running while you are logged out: loginctl enable-linger \"\$USER\""
}

main() {
    local service=1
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

    say "Step 1/6: Python environment"
    setup_venv
    say "Step 2/6: maa-cli"
    find_maa
    say "Step 3/6: MaaCore"
    ensure_core
    say "Step 4/6: local.env"
    ensure_local_env
    record_maa_path
    say "Step 5/6: 合成数量 hook"
    build_hook
    if [[ $service -eq 1 ]]; then
        say "Step 6/6: user service"
        install_service
    else
        say "Step 6/6: skipped (--no-service). Start the app with: scripts/run.sh"
    fi
    say "Done. Open http://$(local_env_value MAA_WEBUI_HOST | sed 's/^$/127.0.0.1/'):$(local_env_value MAA_WEBUI_PORT | sed 's/^$/3001/')/"
}

# Run only when executed, so the functions can be sourced (e.g. to test the download step on its own).
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
