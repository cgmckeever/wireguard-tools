# puck-lib.sh: what puck.sh's steps share on every kind of puck. bin/tpk-ctl
# streams it after the settings and ids.sh, then the puck's own target file
# (puck-debian.sh or puck-openwrt.sh), then puck.sh.
#
# Each interface is described the same way everywhere: as a WireGuard config in
# $WG/<interface>.conf (with tunnel-puck's exit, if any, in its PostUp line). A
# target applies it its own way (wg-quick, or netifd), so reading a mode, listing
# the interfaces and changing a mode are the same code on every puck.
#
# A target file defines, each one taking over what differs:
#   target_init <box>            packages, updates, watchdog; cloudflared with CF_TOKEN (OpenWrt: <box> as the hostname)
#   target_link_setup            WireGuard's packages, forwarding, then target_files
#   target_files                 tunnel-puck's own service files and hooks (restart on failure, the exit
#                                moved when the uplink changes): no packages, links or settings (update)
#   target_wg_apply <if>         bring <if> up from $WG/<if>.conf (restarted if CHANGED=1)
#   target_wg_ensure <if>        bring <if> up as it is
#   target_wg_restart <if>       restart <if> after its .conf changed (mode), and say how it went
#   target_wg_down <if>          take <if> down for good (its files are the caller's)
#   target_dns                   the DNS resolver for a tpk link's clients
#   target_own_lan_setup         what the puck-LAN jump needs to reach the puck's own LAN
#                                (OpenWrt: fw4 forwarding tpk to lan; a Pi has no LAN of its own)
#   target_has_wifi              true when it can manage Wi-Fi
#   target_wifi_names            the saved Wi-Fi networks, on one line
#   target_wifi_list|add|sync|remove   the wifi-* steps
#   target_wifi_foreign          stations a wifi add or sync would switch off (asked first)
#   target_wifi_export           every saved network, with its state and password (wifi edit)
#   target_ap <list|sync|use>    the access points it broadcasts (OpenWrt; a Pi says it can't)
#   target_jump_dns [on|off]     Puck DNS, the jumps' devices' DNS answered by the puck: DNS=, or set it (OpenWrt; a Pi says it can't)
#   target_https <show|on|off>   the web page's HTTPS (OpenWrt; a Pi says it has none)
#   target_check                 what's here and what would clash (reads only)
#   target_port [wan|lan|priority [high|low]]  the ethernet port: PORT=, move it, or its priority (OpenWrt)
#   target_box_lan [<addr/bits>] the box's own LAN address: LAN=, or set it (OpenWrt)
#   target_pucknet               pucknet, the link between the boxes, from PUCKNET_* (its helper placed)
#   target_test_cloudflared      PASS/FAIL/INFO for the emergency door
#   target_test_link_tpk         PASS/FAIL for a tpk link's DNS
#   target_undo_link             a link's own extras (its DNS)
#   target_undo <all|"">         what the links share (and with all, cloudflared)

WG=/etc/wireguard
EXIT_SCRIPT=/usr/local/sbin/tunnel-puck-exit
# A gateway switched off on the puck's own page (tunnel-puck-gateway, OpenWrt): its file
# says "link" or "clients"; none, it's on. A Pi has no page, so never one.
OFF_DIR=/etc/tunnel-puck/off
gw_off() { cat "$OFF_DIR/$1" 2>/dev/null || true; }

log() { printf '==> %s\n' "$*" >&2; }
die() { printf 'puck.sh: %s\n' "$*" >&2; exit 1; }
need() { for v in "$@"; do eval "x=\${$v:-}"; [ -n "$x" ] || die "$v is not set"; done; }

# put <mode> <path>: write stdin to <path> if it differs; CHANGED=1 when it did, and
# the interface restarts.
CHANGED=0
put() {
    mkdir -p "$(dirname "$2")"
    # Beside it, so the move is a rename; a dot file, which hotplug's and init's lists skip.
    tmp=$(mktemp "$(dirname "$2")/.$(basename "$2").XXXXXX")
    cat > "$tmp" || { rm -f "$tmp"; return 1; }
    if [ -f "$2" ] && cmp -s "$tmp" "$2"; then rm -f "$tmp"; chmod "$1" "$2"; return 0; fi
    chmod "$1" "$tmp"; mv -f "$tmp" "$2"; CHANGED=1; log "wrote $2"
}

# keypair <name>: make $WG/<name>.key if missing (never printed), write .pub, print the public key.
keypair() {
    [ -d "$WG" ] || { mkdir -p "$WG"; chmod 700 "$WG"; }    # Debian's wireguard-tools makes it; OpenWrt's doesn't
    [ -s "$WG/$1.key" ] || { wg genkey > "$WG/$1.key"; log "made $WG/$1.key"; }
    chmod 600 "$WG/$1.key"
    wg pubkey < "$WG/$1.key" > "$WG/$1.pub"
    cat "$WG/$1.pub"
}

# The exit mode written in an interface's .conf (egress if none yet).
current_mode() {
    sed -n "s|^PostUp = $EXIT_SCRIPT up %i \([a-z+]*\).*$|\1|p" "$WG/$1.conf" 2>/dev/null | head -n 1 | grep . || echo egress
}
# exit_args <mode>: what an interface's PostUp gives tunnel-puck-exit up: the mode, and for
# the modes that let a LAN in, its map (the LAN as the gateway reaches it): the link's
# LAN_MAP for the LAN the puck is on, PUCK_MAP for the puck's own.
exit_args() { case "$1" in egress+lan|lan) echo "$1 $LAN_MAP" ;; puck) echo "$1 $PUCK_MAP" ;; *) echo "$1" ;; esac; }

# jump_vars main|lan|lanonly|pucklan: the names and addresses of that reverse tunnel: a
# WireGuard server on the puck that the gateway reaches in through, over its link
# (wgt calls it a jump).
jump_vars() {
    need_link
    case "$1" in
        main) JIF=$RTUN_IF     JADDR=$JUMP_NET.1/30 JPEER=$JUMP_NET.2 JPORT=$RTUN_PORT     JFILE=jump-for-gateway$LINK_N.conf     JMODE=egress ;;
        lan)  JIF=$RTUN_LAN_IF JADDR=$JUMP_NET.5/30 JPEER=$JUMP_NET.6 JPORT=$RTUN_LAN_PORT JFILE=jump-for-gateway$LINK_N-lan.conf JMODE=egress+lan ;;
        lanonly) JIF=$RTUN_LO_IF JADDR=$JUMP_NET.9/30 JPEER=$JUMP_NET.10 JPORT=$RTUN_LO_PORT JFILE=jump-for-gateway$LINK_N-lanonly.conf JMODE=lan ;;
        pucklan) JIF=$RTUN_PL_IF JADDR=$JUMP_NET.13/30 JPEER=$JUMP_NET.14 JPORT=$RTUN_PL_PORT JFILE=jump-for-gateway$LINK_N-pucklan.conf JMODE=puck ;;
        *) die "jump needs main, lan, lanonly or pucklan" ;;
    esac
}

uplink() { "$EXIT_SCRIPT" uplink 2>/dev/null || echo none; }
lan_net() { "$EXIT_SCRIPT" lan 2>/dev/null || true; }    # the LAN, 192.168.1.0/24 (nothing: none)
own_lan_net() { "$EXIT_SCRIPT" own-lan 2>/dev/null || true; }    # the puck's own LAN, 10.20.30.0/24 (nothing: none)

FAILED=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILED=1; }
check() { if eval "$2" >/dev/null 2>&1; then pass "$1"; else fail "$1"; fi; }

handshake_age() {   # seconds since <interface>'s newest handshake (99999: none)
    t=$(wg show "$1" latest-handshakes 2>/dev/null | awk '$2 > m {m = $2} END {print m + 0}')
    if [ "${t:-0}" -gt 0 ]; then echo $(( $(date +%s) - t )); else echo 99999; fi
}
