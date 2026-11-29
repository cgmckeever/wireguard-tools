#!/usr/bin/env bash
# canary-timing.sh — the watchdogs under real timing, on a staging server:
# what CI's pure tests (watchdog.decide, restore_wg0_rules with a fake clock) can't show.
# Run on the server, as root, from the checkout (or streamed: WGT_DIR names the checkout):
#   tools/canary-timing.sh --staging <name> [--yes] [--dry-run] [warp] [jump] [networkd]
#   (none named: all three, ~12 min). <name> must be this server's SERVER_NAME, and is
#   asked for again before it starts (--yes for that where there's no terminal; staging.sh).
#
#   warp      WARP silent (its endpoint's UDP dropped here): after WATCHDOG_STALE and two
#             watchdog runs, a new source port, and nothing restarted; handshakes again
#             once the drop is lifted.
#   jump      an idle provider jump (no clients) started while its hold file is fresh stays
#             up through the exit watchdog's runs (EXIT_HOLD, what `jump test` relies on);
#             once the hold goes, the watchdog takes it down (no client within EXIT_IDLE).
#   networkd  systemd-networkd restarted, and wg0's rules (taken by it, or else one taken
#             away by hand, as networkd or an `ip rule flush` would): the device watchdog puts
#             them back (a wg0 restart) within a few runs; wgt test passes after.
#
# What it changes it undoes as it ends, however it ends (the drop rule, the hold file,
# the jump it started). It restarts networkd and, through the watchdog, wg0: devices on
# the server reconnect. --dry-run says what each check would do and changes nothing.
set -uo pipefail
cd "${WGT_DIR:-$(dirname "$0")/..}" || exit 2
usage() { echo "usage: $0 --staging <name> [--yes] [--dry-run] [warp] [jump] [networkd]" >&2; exit 2; }
DRY=0 YES=0 NAME="" checks=()
while [ $# -gt 0 ]; do
    case "$1" in
        --staging) [ $# -ge 2 ] || usage; NAME="$2"; shift ;;
        --yes) YES=1 ;;
        --dry-run) DRY=1 ;;
        warp|jump|networkd) checks+=("$1") ;;
        *) usage ;;
    esac
    shift
done
[ ${#checks[@]} -gt 0 ] || checks=(warp jump networkd)
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 2; }
# Streamed ahead of this (cat tools/staging.sh tools/canary-timing.sh | ssh … bash -s), the
# guard is already here; from the checkout, it's read from there.
type staging_guard >/dev/null 2>&1 || . tools/staging.sh
if [ "$DRY" = 1 ]; then
    [ -n "$NAME" ] && [ "$(staging_name)" = "$NAME" ] || { echo "this server is '$(staging_name)', not '$NAME': refusing" >&2; exit 2; }
else
    staging_guard "$NAME" "$YES" 0 \
        "WARP's endpoint dropped until the watchdog moves it: the server's WARP traffic stalls" \
        "a provider jump started and left to the exit watchdog" \
        "systemd-networkd restarted, wg0's rules taken away and wg0 restarted: devices on it drop"
fi
# The timings, from the code that keeps them (wgt/const.py).
read -r STALE HOLD GAP < <(python3 -c 'from wgt.const import WATCHDOG_STALE as s, EXIT_HOLD as h, RULES_RESTART_GAP as g; print(s, h, g)')
state() { sed -n "s/^$1=//p" /etc/wireguard/wg-tools.state | tail -n 1; }
WARP_IF=$(state WARP_IF); WG_IF=$(state WG_IF)
pass=0 fail=0 skip=0
ok() { echo "  PASS $*"; pass=$((pass + 1)); }
no() { echo "  FAIL $*"; fail=$((fail + 1)); }
info() { echo "  INFO $*"; }
skipped() { echo "  SKIP $*"; skip=$((skip + 1)); }
say() { echo "==> $*"; }
do_() { if [ "$DRY" = 1 ]; then echo "    would: $*"; else "$@"; fi; }
# wait_for <seconds> <command...>: true as soon as the command is (checked every 2s).
wait_for() { local t=$1 i=0; shift; while [ "$i" -lt "$t" ]; do "$@" && return 0; sleep 2; i=$((i + 2)); done; return 1; }
hs_age() { local t; t=$(wg show "$1" latest-handshakes 2>/dev/null | awk '{print $2}' | sort -n | tail -n 1); echo $(( $(date +%s) - ${t:-0} )); }
started() { systemctl show -p ActiveEnterTimestampMonotonic --value "wg-quick@$1"; }
# What the waits ask, read afresh on each try (an argument's $(...) would be read once).
port_moved() { [ "$(wg show "$WARP_IF" listen-port)" != "$1" ]; }
hs_fresh() { [ "$(hs_age "$1")" -lt 60 ]; }
jump_down() { ! ip link show "px-$1" >/dev/null 2>&1 && ! ip link show "wx-$1" >/dev/null 2>&1; }
rules_now() { ip rule; ip -6 rule; }
rules_are() { [ "$(rules_now)" = "$1" ]; }

DROP="" HOLDFILE="" STARTED_JUMP=""
cleanup() {
    [ -z "$DROP" ] || { iptables -D OUTPUT $DROP 2>/dev/null || true; }
    [ -z "$HOLDFILE" ] || rm -f "$HOLDFILE"
    [ -z "$STARTED_JUMP" ] || systemctl stop "wg-quick@px-$STARTED_JUMP" "wg-quick@wx-$STARTED_JUMP" 2>/dev/null || true
}
trap cleanup EXIT

check_warp() {
    say "warp: $WARP_IF silent -> a new source port after ${STALE}s and two runs, nothing restarted"
    [ -n "$WARP_IF" ] && ip link show "$WARP_IF" >/dev/null 2>&1 || { skipped "no WARP interface up"; return; }
    local ep port0 unit0 since
    ep=$(wg show "$WARP_IF" endpoints | awk '{print $2; exit}')
    port0=$(wg show "$WARP_IF" listen-port); unit0=$(started "$WARP_IF"); since=$(date '+%Y-%m-%d %H:%M:%S')
    info "endpoint $ep, source port $port0, last handshake $(hs_age "$WARP_IF")s ago"
    DROP="-p udp -d ${ep%:*} --dport ${ep##*:} -m comment --comment wgt-canary -j DROP"
    # shellcheck disable=SC2086
    do_ iptables -I OUTPUT $DROP
    [ "$DRY" = 1 ] && { echo "    would: wait (up to $((STALE + 240))s) for the port to change, lift the drop, wait for a handshake"; DROP=""; return; }
    if wait_for $((STALE + 240)) port_moved "$port0"; then
        ok "the WARP watchdog moved $WARP_IF off port $port0 (to $(wg show "$WARP_IF" listen-port)) once silent"
    else
        no "$WARP_IF still on port $port0 after $((STALE + 240))s of silence"
    fi
    # shellcheck disable=SC2086
    iptables -D OUTPUT $DROP; DROP=""
    journalctl -q -t wg-tools-warp-watchdog --since "$since" | grep -q "no handshake for over ${STALE}s; moved from port $port0" \
        && ok "it said so in the journal" || no "no warp-watchdog line in the journal since $since"
    [ "$(started "$WARP_IF")" = "$unit0" ] && ok "wg-quick@$WARP_IF wasn't restarted" || no "wg-quick@$WARP_IF was restarted"
    wait_for 120 hs_fresh "$WARP_IF" && ok "$WARP_IF handshakes again with the drop lifted" \
        || no "$WARP_IF has no handshake within 120s of the drop lifted"
}

check_jump() {
    local code
    # An idle provider jump with no clients (not a puck's: those are reached over a link).
    code=$(bin/wgt jump list | awk 'NR > 1 && $(NF-1) == 0 && $NF !~ /^10\.99\.0\./ && $0 ~ / idle / {print $1; exit}')
    say "jump: ${code:-none} held up while its hold is fresh (${HOLD}s), down once it goes"
    [ -n "$code" ] || { skipped "no idle provider jump without clients"; return; }
    ip link show "px-$code" >/dev/null 2>&1 && { skipped "px-$code is already up"; return; }
    HOLDFILE=/run/wg-tools-exit-watchdog.$code.hold
    do_ touch "$HOLDFILE"
    do_ systemctl start "wg-quick@px-$code"; STARTED_JUMP=$code
    [ "$DRY" = 1 ] && { echo "    would: wait 30s (it stays up), remove the hold, wait for the watchdog to take it down"; HOLDFILE="" STARTED_JUMP=""; return; }
    sleep 30
    ip link show "px-$code" >/dev/null 2>&1 && ok "px-$code stayed up through 3 runs while held" || no "px-$code went down while held"
    touch "$HOLDFILE"; rm -f "$HOLDFILE"; HOLDFILE=""
    if wait_for 40 jump_down "$code"; then
        ok "the exit watchdog took px-$code down once the hold went (no client)"; STARTED_JUMP=""
    else
        no "px-$code still up 40s after its hold went"
    fi
}

check_networkd() {
    say "networkd: restarted; wg0's rules back within a few device-watchdog runs"
    systemctl is-active -q systemd-networkd || { skipped "systemd-networkd isn't running here"; return; }
    local last before mid since
    last=$(cat "/run/wg-tools-device-watchdog.rules" 2>/dev/null || echo 0)
    if [ $(( $(date +%s) - ${last:-0} )) -lt "$GAP" ]; then
        skipped "the device watchdog restarted $WG_IF $(( $(date +%s) - last ))s ago: it waits ${GAP}s between restarts"; return
    fi
    before=$(rules_now); since=$(date '+%Y-%m-%d %H:%M:%S')
    do_ systemctl restart systemd-networkd
    [ "$DRY" = 1 ] && { echo "    would: compare ip rule, wait (up to 60s) for it to be as before, run wgt test"; return; }
    sleep 3
    mid=$(rules_now)
    if [ "$mid" = "$before" ]; then
        # Its own rules kept (ManageForeignRoutingPolicyRules, the networkd version): take one of
        # wg0's away by hand, as networkd or an `ip rule flush` would, so the put-back still runs.
        # One of its PostUp's own (the first "from <subnet> lookup <table>"), exactly as added.
        local spec
        spec=$(grep -o 'ip rule add from [^;]*lookup [0-9]* priority [0-9]*' "/etc/wireguard/$WG_IF.conf" | head -n 1)
        spec=${spec#ip rule add }
        [ -n "$spec" ] || { no "no rule in $WG_IF's PostUp to take away"; return; }
        info "networkd left $WG_IF's rules alone; taking away its rule '$spec' instead"
        # shellcheck disable=SC2086
        ip rule del $spec
    else
        info "networkd took $(diff <(echo "$before") <(echo "$mid") | grep -c '^<') rule(s)"
    fi
    wait_for 60 rules_are "$before" && ok "the device watchdog put them all back" \
        || no "the rules aren't as before 60s on"
    journalctl -q -t wg-tools-device-watchdog --since "$since" | grep -q "was running without its rules" \
        && ok "it said so in the journal" || no "no device-watchdog line in the journal since $since"
    wait_for 30 bin/wgt test >/dev/null 2>&1 && ok "wgt test passes" || no "wgt test fails after networkd's restart"
}

for c in "${checks[@]}"; do "check_$c"; done
echo "== $pass passed, $fail failed, $skip skipped$([ "$DRY" = 1 ] && echo ' (dry run: nothing changed)')"
[ "$fail" = 0 ]
