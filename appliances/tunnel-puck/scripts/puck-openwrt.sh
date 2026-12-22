# puck-openwrt.sh: puck.sh's target for OpenWrt (22.03 or later): apk or opkg, uci,
# netifd's WireGuard interfaces, fw4, procd, Travelmate for Wi-Fi. The functions
# puck-lib.sh lists.
#
# tunnel-puck changes only what's its own, by name: the interfaces it names
# (wgpk_<gateway>, wgpke_<gateway>, ...) and their peers (<interface>_peer), and uci sections
# named tpk_* (firewall tpk_zone, tpk_fwd_wan), the box's Wi-Fi and port (owrt_*, owrt-port,
# shared with wrt: openwrt-lib.sh), and the uplink networks it makes put in the router's wan zone (and taken out
# again). Everything else is read, never written, except the web server (uhttpd.main) when
# asked by name (https on|off). Each interface's
# /etc/wireguard/<interface>.conf stays the description of it (as on Debian);
# target_wg_apply turns it into netifd's settings.

# The shared OpenWrt code (appliances/routers/openwrt/scripts/openwrt-lib.sh) is streamed ahead of this, with
# these as tunnel-puck's names in it.
OWN=tpk OWNER=tunnel-puck CTL=tpk-ctl THING=puck OWN_DIR=/etc/tunnel-puck

HOTPLUG=/etc/hotplug.d/iface/90-tunnel-puck
SYSCTL=/etc/sysctl.d/99-tunnel-puck.conf
GATEWAY_SCRIPT=/usr/local/sbin/tunnel-puck-gateway   # one gateway's link or clients off (tpk-ctl installs it)

target_init() {
    if [ -n "$CF_TOKEN" ]; then
        die "no cloudflared on an OpenWrt puck (too big for most routers): empty SSH_CLOUDFLARE in its puck.conf"
    fi
    owrt_hostname "$1"              # the name the tools store it under, not PUCK_NAME
    owrt_wifi_bootstrap             # no uplink yet: the box's wifi.conf's first network, by itself
    pkg_add curl travelmate wireguard-tools kmod-wireguard
    # LuCI, when the router has it: its pages for WireGuard interfaces and for Travelmate.
    [ ! -d /www/luci-static ] || pkg_add luci-proto-wireguard luci-app-travelmate
    log "no CF_TOKEN (SSH_CLOUDFLARE is empty): no cloudflared, so no emergency door"
    log "OpenWrt has no automatic updates: a new release is a reflash (sysupgrade); procd already runs the hardware watchdog"
    if ! has_proto wireguard; then
        # netifd reads its protocols only when it starts: once, a second from now, detached
        # (the ssh session this runs in pauses while the network comes back).
        # wifi up after it: a restart leaves the Wi-Fi stations down (seen on 25.12).
        ( sleep 1; /etc/init.d/network restart; sleep 3; wifi up ) </dev/null >/dev/null 2>&1 &
        log "init done; the network restarts in a second so netifd has WireGuard (back in about 30s)"
        return 0
    fi
    log "init done"
}

target_link_setup() {
    pkg_add wireguard-tools kmod-wireguard
    has_proto wireguard || die "netifd doesn't have WireGuard yet: run tpk-ctl init (it restarts the network once), then this again"
    if [ "$(sysctl -n net.ipv4.ip_forward)" != 1 ]; then
        put 644 "$SYSCTL" <<'EOF'
net.ipv4.ip_forward=1
EOF
        sysctl -p "$SYSCTL" >/dev/null
    fi
    # The links and jumps: from the gateway in (the link, the jumps' ports), and on to
    # the uplink (wan, where every uplink is: the router's, and any tunnel-puck makes).
    owrt_uplink_migrate              # an older tunnel-puck's own uplink zone tpk_up: into wan
    fw_zone tpk_zone tpk ACCEPT      # input ACCEPT: the gateway reaches the puck's ssh and LuCI over the link
    fw_forward tpk_fwd_wan tpk wan
    fw_commit
    target_files
}

target_files() {
    # LuCI's System > Startup: tunnel-puck (Start/Stop its links and jumps; Enable/Disable
    # them at boot) and owrt-port (Start: the port is the uplink; Stop: the LAN).
    # Its interfaces don't start on their own (auto 0): the service brings them up. It
    # starts at boot from when it's first installed; after that, Enable/Disable is yours.
    [ -e /etc/init.d/tunnel-puck ] && first="" || first=1
    put 755 /etc/init.d/tunnel-puck <<'EOF'
#!/bin/sh /etc/rc.common
# tunnel-puck: its links and jumps. LuCI's System > Startup: Start/Stop them, Enable/Disable at boot.
START=99
STOP=10
links() { for f in /etc/wireguard/wgpk*.conf; do [ -e "$f" ] && basename "$f" .conf; done; }
# held <if>: its gateway's link or clients switched off (tunnel-puck-gateway), so it stays down.
held() { /usr/local/sbin/tunnel-puck-gateway held "$1" >/dev/null 2>&1; }
start() {
	rm -f /var/run/tunnel-puck.stopped
	# Fail closed first: nothing is forwarded from an interface until its exit is up.
	[ ! -x /usr/local/sbin/tunnel-puck-exit ] || /usr/local/sbin/tunnel-puck-exit base
	for i in $(links); do held "$i" || ifup "$i"; done
	logger -t tunnel-puck "started: $(links | tr '\n' ' ')"
}
stop() {
	touch /var/run/tunnel-puck.stopped
	for i in $(links); do ifdown "$i"; done
	logger -t tunnel-puck "stopped"
}
EOF
    owrt_port_service                # the box's port's switch (owrt-port, placed by tpk-ctl)
    [ ! -e "$WIFI_HELPER" ] || wifi_helper     # the box's Wi-Fi's, where a wifi sync put it
    [ -z "$first" ] || /etc/init.d/tunnel-puck enable
    # Each exit follows its interface up and down, and the uplink when it changes; a
    # link that couldn't start (no network yet at boot) tries again when one comes up,
    # unless tunnel-puck is stopped or disabled, or its gateway's link or clients are off.
    put 755 "$HOTPLUG" <<'EOF'
#!/bin/sh
# tunnel-puck: exits follow their interfaces, and the uplink (puck-openwrt.sh).
EXIT=/usr/local/sbin/tunnel-puck-exit
case "$INTERFACE" in
    pucknet) exit 0 ;;                      # the link between the boxes: not an uplink
    wgpk*)
        case "$ACTION" in
            # The exit's arguments as its config's PostUp gives them: the mode (and a LAN map).
            ifup) args=$(sed -n 's|^PostUp = .*tunnel-puck-exit up %i \([a-z+][a-z+]*\( [0-9./]*\)\{0,1\}\)$|\1|p' "/etc/wireguard/$INTERFACE.conf" 2>/dev/null | head -n 1)
                  # shellcheck disable=SC2086
                  [ -z "$args" ] || "$EXIT" up "$INTERFACE" $args 2>&1 | logger -t tunnel-puck-exit ;;
            ifdown) "$EXIT" down "$INTERFACE" 2>&1 | logger -t tunnel-puck-exit ;;    # its config may be gone already
        esac ;;
    *)
        case "$ACTION" in ifup|ifdown|ifupdate) "$EXIT" refresh 2>&1 | logger -t tunnel-puck-exit ;; esac
        [ "$ACTION" = ifup ] || exit 0
        [ ! -e /var/run/tunnel-puck.stopped ] && /etc/init.d/tunnel-puck enabled || exit 0
        for f in /etc/wireguard/wgpk*.conf; do
            [ -e "$f" ] || continue
            i=$(basename "$f" .conf)
            ubus call "network.interface.$i" status 2>/dev/null | grep -q '"up": true' && continue
            # one whose gateway's link or clients are switched off (tunnel-puck-gateway) stays down
            /usr/local/sbin/tunnel-puck-gateway held "$i" >/dev/null 2>&1 || ifup "$i"
        done ;;
esac
EOF
    # Its files, kept in the box's backups and through a sysupgrade: the links' keys and
    # confs (/etc/wireguard) and the gateways switched off with them.
    owrt_keep tunnel-puck /etc/wireguard/ "$OWN_DIR/" /etc/init.d/tunnel-puck '/etc/rc.d/*tunnel-puck' \
        "$HOTPLUG" "$SYSCTL" /usr/local/sbin/tunnel-puck-exit "$GATEWAY_SCRIPT" /usr/local/sbin/tunnel-puck-status \
        /www/luci-static/resources/view/tunnel-puck.js /usr/share/luci/menu.d/luci-app-tunnel-puck.json \
        /usr/share/rpcd/acl.d/luci-app-tunnel-puck.json
}

# --- the interfaces: /etc/wireguard/<if>.conf, in netifd's words ---

conf_value() { sed -n "s/^$2 = //p" "$WG/$1.conf" | head -n 1; }    # <if> <key>: the first value
is_up() { ubus call "network.interface.$1" status 2>/dev/null | grep -q '"up": true'; }
# gw_held <if>: its gateway's link or clients switched off on the puck (tunnel-puck-gateway),
# saying so on stdout; status 1 when it isn't.
gw_held() { "$GATEWAY_SCRIPT" held "$1" 2>/dev/null; }

target_wg_apply() {
    i="$1" p="$1_peer"
    before=$(uci -q show "network.$i" || true; uci -q show "network.$p" || true)
    uci -q delete "network.$i" || true
    uci -q delete "network.$p" || true
    uci set "network.$i=interface"
    uci set "network.$i.proto=wireguard"
    uci set "network.$i.auto=0"                 # the tunnel-puck service brings it up
    # The key through uci batch's stdin (printf is the shell's own), never a command line.
    printf "set network.%s.private_key='%s'\n" "$i" "$(cat "$WG/$i.key")" | uci batch >/dev/null
    uci add_list "network.$i.addresses=$(conf_value "$i" Address)"
    uci set "network.$i.mtu=$(conf_value "$i" MTU)"
    v=$(conf_value "$i" ListenPort); [ -z "$v" ] || uci set "network.$i.listen_port=$v"
    uci set "network.$p=wireguard_$i"
    uci set "network.$p.description=$(sed -n '1s/^# //p' "$WG/$i.conf")"
    uci set "network.$p.public_key=$(conf_value "$i" PublicKey)"
    v=$(conf_value "$i" Endpoint)
    [ -z "$v" ] || { uci set "network.$p.endpoint_host=${v%:*}"; uci set "network.$p.endpoint_port=${v##*:}"; }
    uci add_list "network.$p.allowed_ips=$(conf_value "$i" AllowedIPs)"
    uci set "network.$p.route_allowed_ips=0"
    v=$(conf_value "$i" PersistentKeepalive); [ -z "$v" ] || uci set "network.$p.persistent_keepalive=$v"
    after=$(uci -q show "network.$i" || true; uci -q show "network.$p" || true)
    uci commit network
    if ! uci -q get firewall.tpk_zone.network | tr ' ' '\n' | grep -qx "$i"; then
        uci add_list "firewall.tpk_zone.network=$i"; FW_CHANGED=1
    fi
    fw_commit
    ubus call network reload
    if [ -e /var/run/tunnel-puck.stopped ]; then log "$i: tunnel-puck is off (Start in LuCI, or tpk-ctl, brings it up)"; return 0; fi
    if why=$(gw_held "$i"); then log "$i stays down: $why"; return 0; fi
    if [ "$before" != "$after" ] || [ "$CHANGED" = 1 ] || ! is_up "$i"; then ifup "$i"; fi
}

# target_wg_ensure <if>: up as it is; its netifd settings made first if it has none yet.
target_wg_ensure() {
    if ! uci -q get "network.$1" >/dev/null; then CHANGED=0; target_wg_apply "$1"; return 0; fi
    [ ! -e /var/run/tunnel-puck.stopped ] || return 0
    ! gw_held "$1" >/dev/null || return 0
    is_up "$1" || ifup "$1"
}

# target_wg_restart <if>: the hotplug hook redoes its exit as it comes back up, a
# moment after ifup: wait (10s at most) for the exit to note the new mode, then say it.
target_wg_restart() {
    if [ -e /var/run/tunnel-puck.stopped ]; then log "$1: tunnel-puck is off, so it stays down (its new mode applies when it starts)"; return 0; fi
    if why=$(gw_held "$1"); then log "$1 stays down: $why (its new mode applies when it's back)"; return 0; fi
    ifdown "$1"; ifup "$1"
    want=$(current_mode "$1") n=0
    while [ "$n" -lt 10 ] && [ "$(cut -d' ' -f3 "/run/tunnel-puck-exit.$1" 2>/dev/null)" != "$want" ]; do
        sleep 1; n=$((n + 1))
    done
    logread | grep 'tunnel-puck-exit:' | tail -n 1 >&2 || true
}

target_wg_down() {
    ! uci -q get "network.$1" >/dev/null || ifdown "$1" >/dev/null 2>&1 || true
    case "$1" in wgpk_*) rm -f "/etc/tunnel-puck/off/${1#wgpk_}" ;; esac      # the gateway's gone: its switch too
    "$EXIT_SCRIPT" down "$1" 2>/dev/null || true     # after it's down (never unfiltered while up); now, not when the hook gets to it
    uci -q delete "network.$1" || true
    uci -q delete "network.$1_peer" || true
    uci commit network
    if uci -q get firewall.tpk_zone.network | tr ' ' '\n' | grep -qx "$1"; then
        uci del_list "firewall.tpk_zone.network=$1"; FW_CHANGED=1; fw_commit
    fi
    ubus call network reload
}

target_dns() {
    die "TPK_ROUTING=tpk (its DNS resolver) isn't on OpenWrt pucks yet: use TPK_ROUTING=wgt"
}

# target_own_lan_setup: the puck-LAN jump reaches the router's own LAN: fw4 forwards the
# links' zone to lan too (tunnel_puck's table still lets each interface reach only what
# its mode allows: only a puck-mode jump gets past it into the LAN).
target_own_lan_setup() {
    uci show firewall | grep -q "\.name='lan'$" || die "this router has no firewall zone named lan, for its own LAN"
    [ -n "$(own_lan_net)" ] || die "this router's lan network has no IPv4 address: the puck-LAN jump has nothing to reach"
    fw_forward tpk_fwd_lan tpk lan
    fw_commit
}

# --- Wi-Fi: the shared Travelmate code, as the target's steps ---

target_has_wifi() { owrt_has_wifi; }
target_wifi_names() { owrt_wifi_names; }
target_wifi_list() { owrt_wifi_list; }
target_wifi_add() { owrt_wifi_add; }
target_wifi_sync() { owrt_wifi_sync; }
target_wifi_remove() { owrt_wifi_remove; }
target_wifi_foreign() { owrt_wifi_foreign; }
target_wifi_export() { owrt_wifi_export; }
target_ap() { "owrt_ap_$1"; }
target_https() { "owrt_https_$1"; }
target_jump_dns() {
    [ -x "$EXIT_SCRIPT" ] || die "$EXIT_SCRIPT is missing: tpk-ctl link installs it"
    "$EXIT_SCRIPT" dns ${1:+"$1"}
}

# --- the ethernet port: the router's LAN, or the uplink (Phase 4): the box's, openwrt-lib.sh's ---

target_port() { owrt_port "$@"; }
target_box_lan() { owrt_lan "${1:-}"; }
target_pucknet() { owrt_pucknet; }           # openwrt-lib.sh's, the same as wrt-ctl's

# --- check: what's here, and what would clash (reads only) ---

CLASHES=0
clash() { printf 'CLASH %s\n' "$*"; CLASHES=1; }
warn() { printf 'WARN  %s\n' "$*"; }
info() { printf 'INFO  %s\n' "$*"; }

# ours_if <section>: an interface tunnel-puck made (a WireGuard one, its peer described by puck.sh).
ours_if() {
    [ "$(uci -q get "network.$1.proto")" = wireguard ] && uci -q get "network.$1_peer.description" | grep -q '^tunnel-puck:'
}

target_check() {
    . /etc/openwrt_release
    major=${DISTRIB_RELEASE%%.*}
    if [ "${major:-0}" -ge 22 ] 2>/dev/null; then pass "OpenWrt $DISTRIB_RELEASE ($DISTRIB_TARGET)"
    else clash "OpenWrt ${DISTRIB_RELEASE:-?}: an OpenWrt puck needs 22.03 or later (fw4)"; fi
    if command -v apk >/dev/null; then info "packages: apk"; else info "packages: opkg"; fi
    [ -x /sbin/fw4 ] && pass "firewall: fw4" || clash "no fw4 (the nftables firewall): reflash a current release"
    [ "$(date +%Y)" -ge 2025 ] && pass "clock: $(date '+%Y-%m-%d %H:%M')" \
        || warn "the clock is at $(date +%Y-%m-%d) (no battery): init sets it, which the package lists need"
    free_kb=$(df -k /overlay 2>/dev/null | awk 'NR == 2 {print $4}')
    if [ "${free_kb:-0}" -ge 400 ]; then pass "free flash: $free_kb KB"
    else clash "free flash: ${free_kb:-?} KB; WireGuard and Travelmate need about 400 KB"; fi
    info "free memory: $(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo) MB"
    missing=""
    for p in wireguard-tools kmod-wireguard travelmate curl; do pkg_has "$p" || missing="$missing $p"; done
    if [ -n "$missing" ]; then info "init installs:$missing"; else pass "packages: wireguard-tools kmod-wireguard travelmate curl"; fi
    has_proto wireguard && pass "netifd has WireGuard" || info "netifd hasn't WireGuard yet: init restarts the network once"
    lan=$(uci -q get network.lan.ipaddr || true) mask=$(uci -q get network.lan.netmask || true)
    case "$lan" in
        '') info "no LAN interface" ;;
        */32) clash "the LAN is $lan: no subnet, so no DHCP (set network.lan.ipaddr to <address>/24)" ;;
        */*) pass "LAN $lan" ;;
        *) if [ -n "$mask" ]; then pass "LAN $lan/$mask"; else clash "the LAN is $lan with no netmask: no subnet, so no DHCP (set it as $lan/24)"; fi ;;
    esac
    case "${lan%/*}" in 10.99.0.*|10.98.*) clash "the LAN ${lan%/*} is in tunnel-puck's own ranges (links 10.99.0.0/24, jumps 10.98.0.0/16): move it" ;; esac
    for s in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)=interface$/\1/p"); do
        case "$s" in
            wgpk*) ours_if "$s" || clash "network.$s isn't tunnel-puck's, but tunnel-puck needs that name: rename it" ;;
            *) [ "$(uci -q get "network.$s.proto")" = wireguard ] || continue
               [ "$(uci -q get "network.$s.auto")" != 0 ] || { info "WireGuard $s: off at boot (auto 0)"; continue; }
               takes=""; ! owrt_takes_default "$s" || takes=1
               if [ -n "$takes" ]; then
                   clash "WireGuard $s comes up at boot and may take the default route: the puck's exit traffic would go into it (set it auto 0, or route_allowed_ips 0)"
               else info "WireGuard $s: not tunnel-puck's, no default route"; fi ;;
        esac
    done
    others=$(owrt_wifi_foreign | awk '{printf "%s%s", s, $0; s = ", "}')
    [ -z "$others" ] || info "the router's own Wi-Fi stations: $others (once the box's wifi.conf is synced, Travelmate switches them on and off; wifi remove all puts them as they were)"
    foreign_up=$(uci -q show travelmate | sed -n "s/^travelmate\.\([^.=]*\)=uplink$/\1/p" | grep -Ev '^(owrt|tpk|wr)_up_' | tr '\n' ' ')
    [ -z "$foreign_up" ] || warn "Travelmate has uplinks tunnel-puck didn't make: $foreign_up"
    info "$(owrt_port_info)"
    [ "$CLASHES" = 0 ] && pass "nothing clashes with tunnel-puck"
    return "$CLASHES"
}

# --- tests and undo ---

target_test_cloudflared() {
    if [ -n "$SSH_CLOUDFLARE" ]; then fail "SSH_CLOUDFLARE is set, but an OpenWrt puck has no cloudflared: empty it"
    else printf 'INFO  no cloudflared (an OpenWrt puck has none): no emergency door if the links go down\n'; fi
}

target_test_link_tpk() { fail "TPK_ROUTING=tpk isn't on OpenWrt pucks yet: use TPK_ROUTING=wgt"; }

target_undo_link() { :; }

target_undo() {
    [ ! -x /etc/init.d/tunnel-puck ] || { /etc/init.d/tunnel-puck disable; rm -f /etc/init.d/tunnel-puck; }
    owrt_port_undo /usr/local/sbin/wrt       # the box's port: as it's set (its helper too, unless unused)
    owrt_pucknet_undo /usr/local/sbin/wrt    # pucknet: kept while wrt is here
    rm -f "${GATEWAY_SCRIPT:?}" /etc/tunnel-puck/dns; rm -rf /etc/tunnel-puck/off     # the gateways switched off, the DNS setting: gone with it
    rm -f /usr/local/sbin/tunnel-puck-status /www/luci-static/resources/view/tunnel-puck.js \
          /usr/share/luci/menu.d/luci-app-tunnel-puck.json /usr/share/rpcd/acl.d/luci-app-tunnel-puck.json
    rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache
    [ ! -x /etc/init.d/rpcd ] || /etc/init.d/rpcd reload    # LuCI's tunnel-puck page gone from its menu
    rm -f "${HOTPLUG:?}" "${SYSCTL:?}" "${KEEP_DIR:?}/tunnel-puck"
    # The links' zone goes; the box's Wi-Fi (owrt_*) stays: it isn't the puck's alone.
    for s in tpk_fwd_wan tpk_fwd_lan tpk_fwd_up tpk_zone; do uci -q delete "firewall.$s" || true; done
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    nft delete table inet tunnel_puck 2>/dev/null || true
    ip rule del to 10.98.0.0/16 lookup main suppress_prefixlength 0 pref 2590 2>/dev/null || true    # exit-openwrt.sh's PUCK_RULE
    ! uci -q show travelmate 2>/dev/null | grep -Eq '^travelmate\.(owrt|tpk|wr)_up_' || log "kept: the box's Wi-Fi (Travelmate's owrt_up_*; wifi remove all takes it)"
}
