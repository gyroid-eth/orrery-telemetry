# Sourced by the launchers and by their pane commands after shell startup.
ags_ego_normalize_path_entry() {
    local entry="$1"
    while [ "$entry" != / ]; do
        case "$entry" in
            */.) entry="${entry%/.}" ;;
            */) entry="${entry%/}" ;;
            *) break ;;
        esac
        [ -n "$entry" ] || entry=/
    done
    printf '%s' "$entry"
}

ags_ego_launch_environment() {
    if [ -n "${AGENTSTACK_EGO_SHIM_DIR:-}" ]; then
        local remaining="${PATH-}:" clean='' separator='' entry marker
        marker="$(ags_ego_normalize_path_entry "$AGENTSTACK_EGO_SHIM_DIR")"
        while [ -n "$remaining" ]; do
            entry="${remaining%%:*}"
            remaining="${remaining#*:}"
            if [ "$(ags_ego_normalize_path_entry "${entry:-.}")" = "$marker" ] ||
                [ "${entry:-.}" -ef "$AGENTSTACK_EGO_SHIM_DIR" ]; then
                continue
            fi
            clean="$clean$separator$entry"
            separator=:
        done
        export PATH="$clean"
    fi
    unset AGENTSTACK_EGO_SHIM_DIR
    if [ "${1:-}" != interop ]; then
        unset WSL_INTEROP
    fi
}

# Both shell callers have already passed this JSON through child_tools.py.
ags_ego_interop_mode() {
    case "$1" in
        *'"browser_mode":"ego"'*|*'"browser_mode":"personal"'*|*'"browser":{'*|*'"chrome_extension":true'*|*'"screen":{'*|*'"orrery-screen"'*)
            printf interop ;;
    esac
}
