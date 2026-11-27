#!/bin/sh
# puck.sh <step> [args]: the puck's side of tunnel-puck. Runs as root.
#
# bin/tpk-ctl on your computer streams this file to the puck over ssh, after the
# settings it needs, ids.sh, puck-lib.sh (what every puck shares) and the puck's
# target (puck-debian.sh or puck-openwrt.sh: what differs). The steps here call
# only the target's functions (puck-lib.sh lists them). To run it on the puck yourself:
#   cat ids.sh puck-lib.sh puck-debian.sh puck.sh | sudo TPK_CONF=/path/to/fleet/pucks/<puck>/gateways/<gateway>.conf sh -s -- <step>
#
# Steps (each is safe to run again):
#   init                 packages, automatic updates, watchdog; cloudflared too when
#                        CF_TOKEN is set (tpk-ctl sends it when SSH_CLOUDFLARE is set)
#   link                 WireGuard and the link to one gateway, wggw<n> (n from TPK_LINK: ids.sh).
#                        Prints PUBKEY=<the puck's public key>; with GATEWAY_PUBKEY set it also
#                        writes and starts wggw<n>
#   jump main|lan|lanonly   TPK_ROUTING=wgt: that link's reverse tunnel: wgrtun<n> (egress),
#                        wgrtunlan<n> (the LAN jump: egress+lan) or wgrtunlo<n> (the LAN-only
#                        jump: lan). Prints JUMPFILE=<path> when it made a new jump file, else
#                        JUMP=exists; lanonly also LAN=<the LAN>, which the gateway routes into it
#   jump-done main|lan|lanonly   delete the jump file once the gateway has it
#   dns                  TPK_ROUTING=tpk: the DNS resolver for that link's puck-exit clients
#   mode <interface> [egress|egress+lan]   switch an exit interface's mode (2.3); none: print it.
#                        wgrtunlo<n> keeps lan, the LAN-only jump's
#   lan                  LAN=<the uplink's subnet, as a network: 192.168.1.0/24>
#   wifi-list            the saved Wi-Fi networks, and which one is in use
#   wifi-add             save the Wi-Fi network WIFI_SSID (password WIFI_PSK; empty: open)
#   wifi-remove          remove the saved Wi-Fi network WIFI_SSID (all: every one)
#   wifi-sync            make tunnel-puck's saved Wi-Fi match WIFI_LIST ("ssid::password"
#                        lines, most preferred first): the first gets the highest priority
#   wifi-foreign         the Wi-Fi stations a wifi-add or wifi-sync would switch off (OpenWrt:
#                        Travelmate takes every station over), one a line
#   check                what's on the puck, and anything that clashes with tunnel-puck
#                        (PASS/INFO/WARN/CLASH; reads only, changes nothing)
#   port [wan|lan]       the ethernet port: PORT=wan (the uplink) or lan; or move it (OpenWrt:
#                        out of the LAN bridge to be the uplink, or back)
#   status               the puck at a glance, as lines for tpk-ctl status: UPLINK=, LAN=,
#                        WIFI=, IP=, then "HS <interface> <seconds since its handshake, none, or down>"
#   test                 PASS/FAIL for the puck itself (cloudflared, uplink, Wi-Fi, public IP)
#   test-link            PASS/FAIL for one link (TPK_LINK) and its rtuns
#   undo-link            remove one link (TPK_LINK) and its rtuns
#   undo [all]           remove every link and the shared parts (all: cloudflared too)
#
# Logs go to stderr; stdout is a step's result: lines tpk-ctl reads (PUBKEY=,
# JUMPFILE=, status's), or shows (wifi-list, the tests' PASS/FAIL).

main() {
    set -eu
    umask 077
    [ "$(id -u)" = 0 ] || die "run as root"
    if [ -n "${TPK_CONF:-}" ]; then . "$TPK_CONF"; fi
    : "${PUCK_NAME:=$(basename "${TPK_CONF:-puck}" .conf | cut -d. -f1)}"
    link_ids
    : "${TPK_ROUTING:=tpk}" "${CF_TOKEN:=}" "${SSH_CLOUDFLARE:=}" "${WIFI_SSID:=}" "${WIFI_PSK:=}" "${WIFI_LIST:=}"
    step="${1:-}"; [ $# -gt 0 ] && shift
    case "$step" in
        init) target_init ;;
        link) do_link ;;
        jump) do_jump "${1:-}" ;;
        jump-done) jump_vars "${1:-}"; rm -f "/etc/wireguard/${JFILE:?}"; log "deleted $JFILE" ;;
        dns) need_link; target_dns ;;
        mode) do_mode "${1:-}" "${2:-}" ;;
        lan) echo "LAN=$(lan_net)" ;;
        wifi-list) target_wifi_list ;;
        wifi-add) target_wifi_add ;;
        wifi-sync) target_wifi_sync ;;
        wifi-remove) target_wifi_remove ;;
        wifi-foreign) target_wifi_foreign ;;
        port) target_port "${1:-}" ;;
        check) target_check ;;
        status) do_status ;;
        test) do_test ;;
        test-link) do_test_link ;;
        undo-link) do_undo_link ;;
        undo) do_undo "${1:-}" ;;
        *) die "unknown step '$step' (see the top of puck.sh)" ;;
    esac
}

do_link() {
    target_link_setup
    need_link
    renamed_link
    echo "PUBKEY=$(keypair "$PK_IF")"
    if [ -z "$GATEWAY_PUBKEY" ]; then
        log "keys ready; $PK_IF is written once GATEWAY_PUBKEY is known (tpk-ctl link does this)"
        return 0
    fi
    need GATEWAY_HOST PUCK_PORT

    exit_lines=""
    if [ "$TPK_ROUTING" = tpk ]; then
        [ -x "$EXIT_SCRIPT" ] || die "$EXIT_SCRIPT is missing (tpk-ctl link installs it)"
        mode=$(current_mode "$PK_IF")
        exit_lines="PostUp = $EXIT_SCRIPT up %i $mode
PostDown = $EXIT_SCRIPT down %i"
    fi
    CHANGED=0
    put 600 "$WG/$PK_IF.conf" <<EOF
# tunnel-puck: the link to the gateway $GATEWAY_HOST (written by puck.sh link)
[Interface]
Address = $PUCK_LINK/30
MTU = 1420
PostUp = wg set %i private-key $WG/$PK_IF.key
$exit_lines

[Peer]
# the gateway
PublicKey = $GATEWAY_PUBKEY
Endpoint = $GATEWAY_HOST:$PUCK_PORT
AllowedIPs = $GATEWAY_LINK/32
PersistentKeepalive = 25
EOF
    target_wg_apply "$PK_IF"
    log "$PK_IF up; the first handshake can take a few seconds"
}

# renamed_link: a link made when the puck's end was wgpk<n> (before 2026-11-28) moves to
# its name now, wggw<n>, keeping its keys. Detached and deaf to the session ending: run
# over that very link, this session drops when the old interface goes down, and the
# move must still finish (a puck with no link and no emergency door needs a power-cycle).
renamed_link() {
    old="wgpk$LINK_N"
    [ -f "$WG/$old.conf" ] && [ ! -f "$WG/$PK_IF.conf" ] || return 0
    log "renaming the link $old to $PK_IF, keys kept (a session over that link drops for a moment)"
    ( trap '' HUP
      target_wg_down "$old"
      for x in conf key pub; do [ ! -f "$WG/$old.$x" ] || mv -f "$WG/$old.$x" "$WG/$PK_IF.$x"; done
      sed -i "s|$WG/$old.key|$WG/$PK_IF.key|" "$WG/$PK_IF.conf"
      CHANGED=1
      target_wg_apply "$PK_IF"
    ) </dev/null >/dev/null 2>&1 &
    wait $!
}

do_jump() {
    jump_vars "$1"
    [ -x "$EXIT_SCRIPT" ] || die "$EXIT_SCRIPT is missing (tpk-ctl link installs it)"
    [ "$JMODE" != lan ] || echo "LAN=$(lan_net)"    # what the gateway sends into the LAN-only jump
    if [ -f "$WG/$JIF.conf" ] && [ "${TPK_RENEW:-}" != 1 ]; then
        target_wg_ensure "$JIF"
        log "$JIF already exists; its jump file was handed over when it was made (TPK_RENEW=1 makes new keys)"
        echo "JUMP=exists"
        return 0
    fi
    # The gateway's private key for this jump is made here and leaves only in the jump
    # file, which tpk-ctl pipes straight to `wgt jump add` and then deletes.
    rm -f "${WG:?}/${JIF:?}.key"
    server_pub=$(keypair "$JIF")
    gateway_key=$(wg genkey)
    gateway_pub=$(printf '%s\n' "$gateway_key" | wg pubkey)
    CHANGED=0
    put 600 "$WG/$JIF.conf" <<EOF
# tunnel-puck: the reverse tunnel, the gateway's way in over $PK_IF; a wgt jump (written by puck.sh jump $1)
[Interface]
Address = $JADDR
ListenPort = $JPORT
MTU = 1420
PostUp = wg set %i private-key $WG/$JIF.key
PostUp = $EXIT_SCRIPT up %i $JMODE
PostDown = $EXIT_SCRIPT down %i

[Peer]
# the gateway, as a jump client
PublicKey = $gateway_pub
AllowedIPs = $JPEER/32
EOF
    put 600 "$WG/$JFILE" <<EOF
[Interface]
PrivateKey = $gateway_key
Address = $JPEER/32

[Peer]
# tunnel-puck ($JIF), reached over the link
PublicKey = $server_pub
Endpoint = $PUCK_LINK:$JPORT
EOF
    gateway_key=""
    target_wg_apply "$JIF"
    echo "JUMPFILE=$WG/$JFILE"
}

do_mode() {
    ifc="$1" mode="$2"
    grep -q "^PostUp = $EXIT_SCRIPT up %i " "$WG/$ifc.conf" 2>/dev/null \
        || die "$ifc has no exit (it's wggw<n> with TPK_ROUTING=tpk, or wgrtun<n> / wgrtunlan<n> / wgrtunlo<n>)"
    if [ -z "$mode" ]; then echo "MODE=$(current_mode "$ifc")"; return 0; fi
    case "$mode" in egress|egress+lan) ;; *) die "mode <interface> [egress|egress+lan]" ;; esac
    # The gateway sends only the LAN into the LAN-only jump: another mode there gives nothing more.
    [ "$(current_mode "$ifc")" != lan ] || die "$ifc is the LAN-only jump's: it stays lan"
    sed -i "s|^PostUp = $EXIT_SCRIPT up %i .*|PostUp = $EXIT_SCRIPT up %i $mode|" "$WG/$ifc.conf"
    target_wg_restart "$ifc"
}

do_test() {
    target_test_cloudflared
    links=$(for f in "$WG"/wggw*.conf; do [ -e "$f" ] && basename "$f" .conf; done | awk '{printf "%s%s", s, $0; s = " "}' || true)
    if [ -n "$links" ]; then
        check "IP forwarding is on" "[ \"\$(sysctl -n net.ipv4.ip_forward)\" = 1 ]"
        printf 'INFO  links: %s\n' "$links"
    else
        printf 'INFO  no links yet (tpk-ctl <puck> gateway add <gateway>)\n'
    fi
    if target_has_wifi; then
        wifi=$(target_wifi_names)
        printf 'INFO  uplink: %s. Saved Wi-Fi: %s\n' "$(uplink)" "${wifi:-none (ethernet only)}"
    fi
    ip=$(curl -s -m 10 https://ifconfig.me || true)
    printf 'INFO  this network'"'"'s public IP: %s\n' "${ip:-unknown}"
    return "$FAILED"
}

# do_status: read-only, quick: no test traffic beyond one public-IP lookup.
do_status() {
    echo "UPLINK=$(uplink)"
    echo "LAN=$(lan_net)"
    if target_has_wifi; then echo "WIFI=$(target_wifi_names)"; fi
    echo "IP=$(curl -4 -s -m 8 https://ifconfig.me || true)"
    for f in "$WG"/wggw*.conf "$WG"/wgrtun*.conf; do
        [ -e "$f" ] || continue
        ifc=$(basename "$f" .conf)
        if ! ip link show "$ifc" >/dev/null 2>&1; then echo "HS $ifc down"
        else age=$(handshake_age "$ifc"); if [ "$age" = 99999 ]; then echo "HS $ifc none"; else echo "HS $ifc $age"; fi; fi
    done
}

# do_test_link: one link (TPK_LINK) and its rtuns.
do_test_link() {
    need_link
    if [ ! -f "$WG/$PK_IF.conf" ]; then fail "$PK_IF isn't set up (tpk-ctl link)"; return "$FAILED"; fi
    check "$PK_IF is up" "ip link show $PK_IF"
    age=$(handshake_age "$PK_IF")
    if [ "$age" -lt 180 ]; then pass "$PK_IF handshake ${age}s ago"; else fail "$PK_IF has no recent handshake (is PUCK_PORT/udp open on the gateway?)"; fi
    check "the gateway answers on the link (ping $GATEWAY_LINK)" "ping -c 2 -W 2 $GATEWAY_LINK"
    for ifc in "$RTUN_IF" "$RTUN_LAN_IF" "$RTUN_LO_IF"; do
        [ -f "$WG/$ifc.conf" ] || continue
        check "$ifc is up ($(current_mode "$ifc"))" "ip link show $ifc"
        if [ "$ifc" = "$RTUN_LO_IF" ] && [ "$(current_mode "$ifc")" != lan ]; then
            fail "$ifc (the LAN-only jump) isn't in mode lan: TPK_RENEW=1 tpk-ctl exit makes it again"
        fi
        age=$(handshake_age "$ifc")
        if [ "$age" -lt 180 ]; then pass "$ifc handshake ${age}s ago"
        else printf 'INFO  %s: no recent handshake (normal while no device uses the jump: wgt brings it up on demand)\n' "$ifc"; fi
    done
    if [ "$TPK_ROUTING" = tpk ]; then
        check "$PK_IF runs the exit rules ($(current_mode "$PK_IF"))" "grep -q '^PostUp = $EXIT_SCRIPT up' $WG/$PK_IF.conf"
        target_test_link_tpk
    fi
    return "$FAILED"
}

# do_undo_link: one link (TPK_LINK), its rtuns and its DNS.
do_undo_link() {
    need_link
    for ifc in "$RTUN_LO_IF" "$RTUN_LAN_IF" "$RTUN_IF" "$PK_IF"; do
        target_wg_down "$ifc"
        rm -f "${WG:?}/${ifc:?}.conf" "${WG:?}/${ifc:?}.key" "${WG:?}/${ifc:?}.pub"
    done
    for m in main lan lanonly; do jump_vars "$m"; rm -f "${WG:?}/${JFILE:?}"; done
    target_undo_link
    log "$PK_IF removed"
}

# do_undo [all]: every link, and what they share.
do_undo() {
    for f in "$WG"/wgrtun*.conf "$WG"/wggw*.conf; do
        [ -e "$f" ] || continue
        target_wg_down "$(basename "$f" .conf)"
    done
    rm -f "${WG:?}"/wggw* "${WG:?}"/wgrtun* "${WG:?}"/jump-for-gateway*.conf "${EXIT_SCRIPT:?}"
    target_undo "${1:-}"
    log "undone"
}

# Everything above is definitions; this line runs it, with stdin closed so that
# nothing inside eats the rest of a script streamed over ssh.
main "$@" < /dev/null
