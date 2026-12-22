#!/bin/sh
# puck.sh <step> [args]: the puck's side of tunnel-puck. Runs as root.
#
# bin/tpk-ctl on your computer streams this file to the puck over ssh, after the
# settings it needs, ids.sh, puck-lib.sh (what every puck shares) and the puck's
# target (puck-debian.sh or puck-openwrt.sh: what differs). The steps here call
# only the target's functions (puck-lib.sh lists them). To run it on the puck yourself
# (on OpenWrt: ids.sh puck-lib.sh ../../routers/openwrt/scripts/openwrt-lib.sh puck-openwrt.sh puck.sh):
#   cat ids.sh puck-lib.sh puck-debian.sh puck.sh | sudo TPK_CONF=/path/to/fleet/appliances/<puck>/puck/gateways/<gateway>.conf sh -s -- <step>
#
# Steps (each is safe to run again):
#   init <box>           packages, automatic updates, watchdog (OpenWrt: <box> as the hostname); cloudflared too when
#                        CF_TOKEN is set (tpk-ctl sends it when SSH_CLOUDFLARE is set)
#   update               tunnel-puck's service files and hooks as they are now; no packages, links or
#                        settings, and no gateway needed (tpk-ctl update places the scripts first)
#   link                 WireGuard and the link to one gateway, wgpk_<gateway> (ids.sh).
#                        Prints PUBKEY=<the puck's public key>; with GATEWAY_PUBKEY set it also
#                        writes and starts wgpk_<gateway>
#   jump main|lan|lanonly|pucklan   TPK_ROUTING=wgt: that link's jump: wgpke_<gateway> (egress),
#                        wgpka_<gateway> (the LAN jump: egress+lan), wgpkl_<gateway> (the LAN-only
#                        jump: lan) or wgpkp_<gateway> (the puck-LAN jump: puck, the puck's own LAN).
#                        Prints JUMPFILE=<path> when it made a new jump file, else JUMP=exists;
#                        lanonly and pucklan also LAN=<its map>, which the gateway routes into it,
#                        and PUCK_LAN=<the LAN it maps onto>
#   jump-done main|lan|lanonly|pucklan   delete the jump file once the gateway has it
#   dns                  TPK_ROUTING=tpk: the DNS resolver for that link's puck-exit clients
#   mode <interface> [egress|egress+lan]   switch an exit interface's mode (2.3); none: print it.
#                        wgpkl_<gateway> keeps lan and wgpkp_<gateway> puck, their jumps'
#   lan                  LAN=<the uplink's subnet, as a network: 192.168.1.0/24>
#   own-lan              LAN=<the puck's own LAN, as a network: 10.20.30.0/24; empty: none>
#   wifi-list            the saved Wi-Fi networks, and which one is in use
#   wifi-add             save the Wi-Fi network WIFI_SSID (password WIFI_PSK; empty: open)
#   wifi-remove          remove the saved Wi-Fi network WIFI_SSID (all: every one)
#   wifi-sync            make tunnel-puck's saved Wi-Fi match WIFI_LIST ("ssid::password"
#                        lines, most preferred first): the first gets the highest priority
#   wifi-foreign         the Wi-Fi stations a wifi-add or wifi-sync would switch off (OpenWrt:
#                        Travelmate takes every station over), one a line
#   wifi-export          every saved network: "WIFI<tab><enabled><tab><connected><tab><ssid>::<password>"
#                        (wifi edit; WIFI_EXACT=1 for wifi-sync: the router's own go, OpenWrt)
#   ap-list | ap-sync | ap-use   OpenWrt: the access points the puck broadcasts (AP_LIST, AP_SSID)
#   jump-dns [on|off]    OpenWrt: Puck DNS, the jumps' devices' DNS answered by the puck (on) or out as asked: DNS=
#   https-show | https-on | https-off   OpenWrt: the web page's HTTPS (uhttpd.main, the router's own: only when asked)
#   check                what's on the puck, and anything that clashes with tunnel-puck
#                        (PASS/INFO/WARN/CLASH; reads only, changes nothing)
#   box-lan [<address/bits>]   the box's own LAN address: LAN=, or set it (LAN=, WAS=; OpenWrt)
#   port [wan|lan]       the ethernet port: PORT=wan (the uplink) or lan; or move it (OpenWrt:
#                        out of the LAN bridge to be the uplink, or back)
#   status               the puck at a glance, as lines for tpk-ctl status: UPLINK=, LAN=, OWN_LAN=,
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
    # shellcheck disable=SC1090    # a settings file, by design wherever TPK_CONF says
    if [ -n "${TPK_CONF:-}" ]; then . "$TPK_CONF"; fi
    # By hand, the names come from TPK_CONF's path, fleet/appliances/<box>/puck/gateways/<gateway>.conf:
    # the puck's is puck.conf's PUCK_NAME beside them, else the box's.
    if [ -n "${TPK_CONF:-}" ]; then
        pconf="$(dirname "$(dirname "$TPK_CONF")")/puck.conf"
        # shellcheck disable=SC1090
        [ -n "${PUCK_NAME:-}" ] || [ ! -f "$pconf" ] || PUCK_NAME=$(. "$pconf"; printf '%s' "${PUCK_NAME:-}")
        : "${PUCK_NAME:=$(basename "$(dirname "$(dirname "$(dirname "$TPK_CONF")")")")}" "${GATEWAY_NAME:=$(basename "$TPK_CONF" .conf)}"
    fi
    link_ids
    : "${PUCKNET_KEY:=}" "${PUCKNET_PSK:=}" "${PUCKNET_PEERS:=}" "${PUCKNET_PORT:=}"
    : "${TPK_ROUTING:=tpk}" "${CF_TOKEN:=}" "${SSH_CLOUDFLARE:=}" "${WIFI_SSID:=}" "${WIFI_PSK:=}" "${WIFI_LIST:=}" "${WIFI_EXACT:=}"
    step="${1:-}"; [ $# -gt 0 ] && shift
    case "$step" in
        init) target_init "${1:-}" ;;     # <box>: its folder's name (fleet/appliances/<box>)
        update) target_files; log "tunnel-puck's files are up to date" ;;
        link) do_link ;;
        jump) do_jump "${1:-}" ;;
        jump-done) jump_vars "${1:-}"; rm -f "/etc/wireguard/${JFILE:?}"; log "deleted $JFILE" ;;
        dns) need_link; target_dns ;;
        mode) do_mode "${1:-}" "${2:-}" ;;
        lan) echo "LAN=$(lan_net)" ;;
        own-lan) echo "LAN=$(own_lan_net)" ;;
        wifi-list) target_wifi_list ;;
        wifi-add) target_wifi_add ;;
        wifi-sync) target_wifi_sync ;;
        wifi-remove) target_wifi_remove ;;
        wifi-foreign) target_wifi_foreign ;;
        wifi-export) target_wifi_export ;;
        ap-list) target_ap list ;;
        ap-sync) target_ap sync ;;
        ap-use) target_ap use ;;
        jump-dns) target_jump_dns "${1:-}" ;;
        https-show) target_https show ;;
        https-on) target_https on ;;
        https-off) target_https off ;;
        port) target_port "$@" ;;
        box-lan) target_box_lan "${1:-}" ;;
        pucknet) target_pucknet ;;        # pucknet, the link between the boxes (PUCKNET_*), its helper placed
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
        exit_lines="PostUp = $EXIT_SCRIPT up %i $(exit_args "$mode")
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

do_jump() {
    jump_vars "$1"
    [ -x "$EXIT_SCRIPT" ] || die "$EXIT_SCRIPT is missing (tpk-ctl link installs it)"
    # What the gateway sends into the LAN-only and puck-LAN jumps: the LAN as it reaches it,
    # fixed for the link (the puck maps it onto that LAN, whichever it is now); and the LAN itself.
    case "$JMODE" in
        lan) echo "LAN=$LAN_MAP"; echo "PUCK_LAN=$(lan_net)" ;;
        puck) target_own_lan_setup; echo "LAN=$PUCK_MAP"; echo "PUCK_LAN=$(own_lan_net)" ;;
    esac
    if [ -f "$WG/$JIF.conf" ] && [ "${TPK_RENEW:-}" != 1 ]; then
        # One made before LAN_MAP: its exit line gains the map (the same mode).
        want="PostUp = $EXIT_SCRIPT up %i $(exit_args "$(current_mode "$JIF")")"
        if ! grep -qxF "$want" "$WG/$JIF.conf"; then
            sed -i "s|^PostUp = $EXIT_SCRIPT up %i .*|$want|" "$WG/$JIF.conf"
            target_wg_restart "$JIF"
        fi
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
PostUp = $EXIT_SCRIPT up %i $(exit_args "$JMODE")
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
        || die "$ifc has no exit (it's wgpk_<gateway> with TPK_ROUTING=tpk, or wgpke_ / wgpka_ / wgpkl_ / wgpkp_<gateway>)"
    if [ -z "$mode" ]; then echo "MODE=$(current_mode "$ifc")"; return 0; fi
    case "$mode" in egress|egress+lan) ;; *) die "mode <interface> [egress|egress+lan]" ;; esac
    # The gateway sends only the LAN into the LAN-only and puck-LAN jumps: another mode there gives nothing more.
    [ "$(current_mode "$ifc")" != lan ] || die "$ifc is the LAN-only jump's: it stays lan"
    [ "$(current_mode "$ifc")" != puck ] || die "$ifc is the puck-LAN jump's: it stays puck"
    sed -i "s|^PostUp = $EXIT_SCRIPT up %i .*|PostUp = $EXIT_SCRIPT up %i $(exit_args "$mode")|" "$WG/$ifc.conf"
    target_wg_restart "$ifc"
}

do_test() {
    target_test_cloudflared
    links=$(for f in "$WG"/wgpk_*.conf; do [ -e "$f" ] && basename "$f" .conf; done | awk '{printf "%s%s", s, $0; s = " "}' || true)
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
    echo "OWN_LAN=$(own_lan_net)"
    if target_has_wifi; then echo "WIFI=$(target_wifi_names)"; fi
    [ ! -x "$EXIT_SCRIPT" ] || "$EXIT_SCRIPT" dns 2>/dev/null || true       # DNS=on|off
    echo "IP=$(curl -4 -s -m 8 https://ifconfig.me || true)"
    for f in "$WG"/wgpk*.conf; do
        [ -e "$f" ] || continue
        ifc=$(basename "$f" .conf)
        if ! ip link show "$ifc" >/dev/null 2>&1; then echo "HS $ifc down"
        else age=$(handshake_age "$ifc"); if [ "$age" = 99999 ]; then echo "HS $ifc none"; else echo "HS $ifc $age"; fi; fi
        case "$ifc" in wgpk_*) off=$(gw_off "${ifc#wgpk_}"); [ -z "$off" ] || echo "OFF ${ifc#wgpk_} $off" ;; esac
    done
    # pucknet, which boxes it's linked with (PUCKNET_SLOT=, PUCKNET <the helper's PEER words>)
    [ ! -x /usr/local/sbin/pucknet ] || /usr/local/sbin/pucknet status 2>/dev/null | sed -n 's/^SLOT=/PUCKNET_SLOT=/p; s/^PEER=/PUCKNET /p'
}

# do_test_link: one link (TPK_LINK) and its rtuns. A link or jumps switched off on the
# puck's page aren't tested: OFF=link or OFF=clients tells tpk-ctl to skip what needs them.
do_test_link() {
    need_link
    if [ ! -f "$WG/$PK_IF.conf" ]; then fail "$PK_IF isn't set up (tpk-ctl link)"; return "$FAILED"; fi
    off=$(gw_off "$GATEWAY_NAME")
    if [ "$off" = link ]; then
        printf 'INFO  %s and its jumps are switched off on the puck (its page, or tunnel-puck-gateway %s on)\n' "$PK_IF" "$GATEWAY_NAME"
        echo "OFF=link"
        return 0
    fi
    check "$PK_IF is up" "ip link show $PK_IF"
    age=$(handshake_age "$PK_IF")
    if [ "$age" -lt 180 ]; then pass "$PK_IF handshake ${age}s ago"; else fail "$PK_IF has no recent handshake (is PUCK_PORT/udp open on the gateway?)"; fi
    check "the gateway answers on the link (ping $GATEWAY_LINK)" "ping -c 2 -W 2 $GATEWAY_LINK"
    if [ "$off" = clients ]; then
        printf 'INFO  its jumps (its clients) are switched off on the puck (its page, or tunnel-puck-gateway %s on)\n' "$GATEWAY_NAME"
        echo "OFF=clients"
    fi
    for ifc in "$RTUN_IF" "$RTUN_LAN_IF" "$RTUN_LO_IF" "$RTUN_PL_IF"; do
        [ -f "$WG/$ifc.conf" ] || continue
        [ "$off" != clients ] || continue
        check "$ifc is up ($(current_mode "$ifc"))" "ip link show $ifc"
        if [ "$ifc" = "$RTUN_LO_IF" ] && [ "$(current_mode "$ifc")" != lan ]; then
            fail "$ifc (the LAN-only jump) isn't in mode lan: TPK_RENEW=1 tpk-ctl exit makes it again"
        fi
        if [ "$ifc" = "$RTUN_PL_IF" ] && [ "$(current_mode "$ifc")" != puck ]; then
            fail "$ifc (the puck-LAN jump) isn't in mode puck: TPK_RENEW=1 tpk-ctl exit makes it again"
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
    for ifc in "$RTUN_PL_IF" "$RTUN_LO_IF" "$RTUN_LAN_IF" "$RTUN_IF" "$PK_IF"; do
        target_wg_down "$ifc"
        rm -f "${WG:?}/${ifc:?}.conf" "${WG:?}/${ifc:?}.key" "${WG:?}/${ifc:?}.pub"
    done
    for m in main lan lanonly pucklan; do jump_vars "$m"; rm -f "${WG:?}/${JFILE:?}"; done
    target_undo_link
    log "$PK_IF removed"
}

# do_undo [all]: every link, and what they share.
do_undo() {
    for f in "$WG"/wgpk[ealp]_*.conf "$WG"/wgpk_*.conf; do
        [ -e "$f" ] || continue
        target_wg_down "$(basename "$f" .conf)"
    done
    rm -f "${WG:?}"/wgpk* "${WG:?}"/jump-for-gateway*.conf "${EXIT_SCRIPT:?}"
    target_undo "${1:-}"
    log "undone"
}

# Everything above is definitions; this line runs it, with stdin closed so that
# nothing inside eats the rest of a script streamed over ssh.
main "$@" < /dev/null
