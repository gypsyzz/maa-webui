# Shell functions shared by the scripts (sourced, not run): instance names, loading the settings of the main
# instance or of an extra one (DESIGN 12.1), and escaping for unit files.

# Extra instance names: letters, digits, - and _, at most 32, starting with a letter or digit (also a unit instance name).
INSTANCE_NAME_RE='^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$'

valid_instance_name() {
    local LC_ALL=C # in other locales [A-Za-z] may also match letters such as é
    [[ "$1" =~ $INSTANCE_NAME_RE ]]
}

# Settings that belong to one instance only: never taken from the project's local.env (or the caller's environment)
# for an extra instance.
INSTANCE_ONLY_VARS=(MAA_WEBUI_PORT MAA_WEBUI_ALLOWED_HOSTS MAA_WEBUI_DATA MAA_WEBUI_NAME MAA_WEBUI_CONTAINER MAA_WEBUI_TOUCH)

# load_settings ROOT [NAME]: export the project's local.env; with NAME, then instances/NAME/local.env, without the
# instance-only values of the first, with instances/NAME/data as the default data folder, NAME as the default name and
# MAA_WEBUI_MAIN_PORT set to the main instance's port (the link back to its instance selector, DESIGN 12.3). Prints the
# reason and returns 1 when NAME is not a valid name, the instance does not exist or it has no port.
load_settings() {
    local root=$1 name=${2:-} dir main_data main_port
    if [[ -f "$root/local.env" ]]; then
        set -a
        # shellcheck disable=SC1091
        . "$root/local.env"
        set +a
    fi
    # Only ever set here, for an extra instance: neither a local.env nor the caller's environment decides it.
    unset MAA_WEBUI_MAIN_PORT
    [[ -n "$name" ]] || return 0
    if ! valid_instance_name "$name"; then
        printf "error: invalid instance name '%s': use letters, digits, - and _ (at most 32, starting with a letter or digit)\n" "$name" >&2
        return 1
    fi
    dir="$root/instances/$name"
    if [[ ! -f "$dir/local.env" ]]; then
        printf "error: instance '%s' does not exist (%s is missing); add it with: scripts/add-instance.sh %s PORT\n" "$name" "$dir/local.env" "$name" >&2
        return 1
    fi
    # A maa-cli that the install script downloaded into the main data folder serves every instance.
    main_data=${MAA_WEBUI_DATA:-data}
    [[ "$main_data" == /* ]] || main_data="$root/$main_data"
    if [[ -z "${MAA_WEBUI_MAA_BIN:-}" && -x "$main_data/bin/maa" ]]; then
        export MAA_WEBUI_MAA_BIN="$main_data/bin/maa"
    fi
    main_port=${MAA_WEBUI_PORT:-3001}
    unset "${INSTANCE_ONLY_VARS[@]}"
    set -a
    # shellcheck disable=SC1090
    . "$dir/local.env"
    set +a
    export MAA_WEBUI_MAIN_PORT="$main_port" MAA_WEBUI_NAME="${MAA_WEBUI_NAME:-$name}"
    if [[ -z "${MAA_WEBUI_PORT:-}" ]]; then
        printf "error: instance '%s' has no MAA_WEBUI_PORT in %s\n" "$name" "$dir/local.env" >&2
        return 1
    fi
    export MAA_WEBUI_DATA="${MAA_WEBUI_DATA:-$dir/data}"
}

# Escape a value for the replacement side of sed s|..|..| and for systemd (% starts a specifier).
unit_escape() {
    local value=${1//%/%%}
    value=${value//\\/\\\\}
    value=${value//&/\\&}
    value=${value//|/\\|}
    printf '%s' "$value"
}
