# staging.sh — the guard for tools that are destructive on the server they run on
# (trial.sh, canary-timing.sh): sourced, not run. Two confirmations, both naming the
# staging server: --staging <name> must be this server's SERVER_NAME, and then the
# name typed again at the prompt (or --yes, for a run with no terminal).

# staging_name: this server's SERVER_NAME, or nothing when it isn't set up.
staging_name() { sed -n 's/^SERVER_NAME=//p' /etc/wireguard/wg-tools.state 2>/dev/null | tail -n 1; }

# staging_check <name> <unset ok: 0|1>: the first confirmation alone (what a dry run needs):
# <name> given, and this server's; exits 2 otherwise. <unset ok> 1 lets a server not set up pass.
staging_check() {
    local want="$1" unset_ok="$2" was
    [ -n "$want" ] || { echo "--staging <name> is required: the name of the staging server this runs on" >&2; exit 2; }
    was=$(staging_name)
    [ -z "$was" ] && [ "$unset_ok" = 1 ] && return 0
    [ "$was" = "$want" ] || { echo "this server is '${was:-not set up}', not '$want': refusing" >&2; exit 2; }
}

# staging_guard <name> <yes: 0|1> <unset ok: 0|1> <what it does...>: returns only when both
# confirmations hold (staging_check, then the name typed again or --yes); exits 2 otherwise.
staging_guard() {
    local want="$1" yes="$2" typed; staging_check "$1" "$3"; shift 3
    echo "This is a destructive process, on '$want' (only ever a staging server):" >&2
    local line; for line in "$@"; do echo "  - $line" >&2; done
    if [ "$yes" = 1 ]; then
        echo "--yes given: going ahead." >&2; return 0
    fi
    { exec 9</dev/tty; } 2>/dev/null || { echo "no terminal to confirm on: run it with ssh -t, or pass --yes" >&2; exit 2; }
    printf "Type the server's name again to proceed: " >&2
    read -r typed <&9 || typed=
    exec 9<&-
    [ "$typed" = "$want" ] || { echo "not confirmed: stopping, nothing changed" >&2; exit 2; }
}
