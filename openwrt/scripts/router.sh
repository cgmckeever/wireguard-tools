#!/bin/sh
# router.sh <step> [args]: an OpenWrt router's side of wrt (WireGuard routing). Runs as
# root. bin/wrt-ctl streams it after the settings it needs and openwrt-lib.sh (what
# OpenWrt targets share).
#
# Steps (each is safe to run again):
#   check                 what's on the router, and anything that would clash (reads only)
#   init                  the packages (WireGuard; Travelmate with WANT_WIFI=1; LuCI's pages
#                         when LuCI is there), then the network restarts once for WireGuard
#   sync                  TUNNELS (the device's configs) become the router's wg_* tunnels, in
#                         zone wr_tun; ones no longer there go; the services and hook
#   status | use <tunnel>|none | killswitch [on|off]   the installed wrt helper's
#   wifi-list | wifi-add | wifi-sync | wifi-remove | wifi-foreign   Wi-Fi, through Travelmate
#   undo                  every wrt tunnel, zone, forwarding, rule and service, and the
#                         router's own LAN-to-wan paths as they were; Wi-Fi stays
#
# wrt changes only what's its own: its tunnels (interfaces wg_* whose peer it described,
# "wrt: ..."), uci sections named wr_*, and /etc/wrt. Everything else is read, never
# written (the kill switch switches the router's own LAN-to-wan paths off, noting how
# they were, for undo).

log() { printf '==> %s\n' "$*" >&2; }
die() { printf 'router.sh: %s\n' "$*" >&2; exit 1; }
need() { for v in "$@"; do eval "x=\${$v:-}"; [ -n "$x" ] || die "$v is not set"; done; }
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILED=1; }
FAILED=0

# put <mode> <path>: stdin to <path> if it differs.
put() {
    tmp=$(mktemp); cat > "$tmp"
    if [ -f "$2" ] && cmp -s "$tmp" "$2"; then rm -f "$tmp"; chmod "$1" "$2"; return 0; fi
    mkdir -p "$(dirname "$2")"
    chmod "$1" "$tmp"; mv -f "$tmp" "$2"; log "wrote $2"
}
uplink() { ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i+1); exit}}' | head -n 1 | grep . || echo none; }

# openwrt-lib.sh's names for wrt.
OWN=wr OWNER=wrt CTL=wrt-ctl THING=router OWN_DIR=/etc/wrt
DIR=/etc/wrt
TABLE=2600                      # wrt's routing table: the tunnel in use's routes, for the LAN only
HELPER=/usr/local/sbin/wrt
HOTPLUG=/etc/hotplug.d/iface/91-wrt

# tunnels: wrt's tunnels: interfaces named wg_*, whose peer wrt described ("wrt: ..."), so a
# wg_ interface made by hand is never taken for one.
tunnels() {
    uci -q show network | sed -n "s/^network\.\(wg_[^.]*\)=interface$/\1/p" | while read -r t; do
        uci -q get "network.${t}_peer.description" 2>/dev/null | grep -q '^wrt: ' && echo "$t"
    done
    return 0
}

helper() { [ -x "$HELPER" ] || die "$HELPER is missing (wrt-ctl sync installs it)"; "$HELPER" "$@"; }

# own_uplink_zone <network>: wrt's uplink zone wr_up (masquerading) with that network in it,
# and the LAN's way to it, wr_bypass_up, which the kill switch turns with wr_bypass.
own_uplink_zone() {
    fw_zone wr_up_zone wr_up REJECT
    uci set firewall.wr_up_zone.masq=1
    uci set firewall.wr_up_zone.mtu_fix=1
    uci -q get firewall.wr_up_zone.network | tr ' ' '\n' | grep -qx "$1" || uci add_list "firewall.wr_up_zone.network=$1"
    fw_forward wr_bypass_up lan wr_up
    fw_forward wr_fwd_up_tun wr_tun wr_up
    FW_CHANGED=1; fw_commit
}

# --- init ---

do_init() {
    pkg_add wireguard-tools kmod-wireguard
    [ "${WANT_WIFI:-}" != 1 ] || pkg_add curl travelmate
    if [ -d /www/luci-static ]; then
        pkg_add luci-proto-wireguard
        [ "${WANT_WIFI:-}" != 1 ] || pkg_add luci-app-travelmate
    fi
    if ! has_proto wireguard; then
        ( sleep 1; /etc/init.d/network restart; sleep 3; wifi up ) </dev/null >/dev/null 2>&1 &
        log "init done; the network restarts in a second so netifd has WireGuard (back in about 30s)"
        return 0
    fi
    log "init done"
}

# --- sync: the device's configs as tunnels ---

# val <file> <key>: its first value; vals: all of them, one a line (comma lists split).
val() { sed -n "s/^$2 *= *//p" "$1" | head -n 1; }
vals() { sed -n "s/^$2 *= *//p" "$1" | tr ',' '\n' | sed 's/^ *//; s/ *$//' | grep .; }

apply_tunnel() {
    i="$1" f="$2" p="$1_peer"
    before=$(uci -q show "network.$i"; uci -q show "network.$p" || true)
    uci -q delete "network.$i" || true
    uci -q delete "network.$p" || true
    uci set "network.$i=interface"
    uci set "network.$i.proto=wireguard"
    uci set "network.$i.auto=0"                   # wrt use (and wrt-tunnel at boot) brings one up
    uci set "network.$i.private_key=$(val "$f" PrivateKey)"
    for a in $(vals "$f" Address); do uci add_list "network.$i.addresses=$a"; done
    for d in $(vals "$f" DNS); do uci add_list "network.$i.dns=$d"; done
    v=$(val "$f" MTU); [ -z "$v" ] || uci set "network.$i.mtu=$v"
    uci set "network.$p=wireguard_$i"
    desc=$(sed -n 's/^# wireguard-tools client: //p' "$f" | head -n 1)
    uci set "network.$p.description=wrt: ${desc:-$(basename "$f" .conf)}"
    uci set "network.$p.public_key=$(val "$f" PublicKey)"
    v=$(val "$f" PresharedKey); [ -z "$v" ] || uci set "network.$p.preshared_key=$v"
    v=$(val "$f" Endpoint)
    [ -z "$v" ] || { uci set "network.$p.endpoint_host=${v%:*}"; uci set "network.$p.endpoint_port=${v##*:}"; }
    for a in $(vals "$f" AllowedIPs); do uci add_list "network.$p.allowed_ips=$a"; done
    # Its routes go into wrt's own table, not the main one: the main table (the uplink's
    # default route, the router's own traffic, the tunnel's way to its server) is never
    # touched, and the LAN's rule (wr_lan) sends only the LAN's traffic into the table.
    uci set "network.$p.route_allowed_ips=1"
    uci set "network.$i.ip4table=$TABLE"
    uci set "network.$i.ip6table=$TABLE"
    v=$(val "$f" PersistentKeepalive); [ -z "$v" ] || uci set "network.$p.persistent_keepalive=$v"
    after=$(uci -q show "network.$i"; uci -q show "network.$p" || true)
    uci -q get firewall.wr_tun_zone.network | tr ' ' '\n' | grep -qx "$i" || { uci add_list "firewall.wr_tun_zone.network=$i"; FW_CHANGED=1; }
    [ "$before" = "$after" ] || { log "tunnel $i: ${desc:-$(basename "$f" .conf)}"; CHANGED_TUNNELS="$CHANGED_TUNNELS $i"; }
}

drop_tunnel() {
    ! ubus call "network.interface.$1" status 2>/dev/null | grep -q '"up": true' || ifdown "$1"
    uci -q delete "network.$1" || true
    uci -q delete "network.$1_peer" || true
    if uci -q get firewall.wr_tun_zone.network | tr ' ' '\n' | grep -qx "$1"; then
        uci del_list "firewall.wr_tun_zone.network=$1"; FW_CHANGED=1
    fi
    rm -f "${DIR:?}/tunnels/${1:?}.conf"
    log "tunnel $1 gone (its config isn't in the device's folder any more)"
}

do_sync() {
    pkg_add wireguard-tools kmod-wireguard
    has_proto wireguard || die "netifd doesn't have WireGuard yet: run wrt-ctl init (it restarts the network once), then this again"
    need TUNNELS
    mkdir -p "$DIR/tunnels"; chmod 700 "$DIR" "$DIR/tunnels"
    # TUNNELS: "@@@ <tunnel>" lines, each followed by its config (private key and all).
    printf '%s\n' "$TUNNELS" | awk -v d="$DIR/tunnels" '
        /^@@@ / {f = d "/" $2 ".conf.new"; printf "" > f; next}
        f {print >> f}'
    TUNNELS=""
    wanted=""
    for n in "$DIR"/tunnels/*.conf.new; do
        [ -e "$n" ] || continue
        t=$(basename "$n" .conf.new); wanted="$wanted $t"
        chmod 600 "$n"; mv -f "$n" "$DIR/tunnels/$t.conf"
    done
    # The zone the tunnels are in, and the LAN's ways out: into a tunnel, and straight
    # (wr_bypass: the kill switch turns it off).
    fw_zone wr_tun_zone wr_tun REJECT
    uci set firewall.wr_tun_zone.masq=1
    uci set firewall.wr_tun_zone.mtu_fix=1
    fw_forward wr_fwd_lan lan wr_tun
    fw_forward wr_bypass lan wan
    lan_rule
    CHANGED_TUNNELS=""
    for t in $wanted; do apply_tunnel "$t" "$DIR/tunnels/$t.conf"; done
    for t in $(tunnels); do
        case " $wanted " in *" $t "*) ;; *) drop_tunnel "$t" ;; esac
    done
    # The device network (# device-network: in the configs): ssh and ping into the router
    # through a tunnel, as wgt's other devices reach each other.
    net=$(sed -n 's/^# device-network: //p' "$DIR"/tunnels/*.conf 2>/dev/null | head -n 1)
    if [ -n "$net" ]; then
        for r in "wr_devnet_ssh tcp 22" "wr_devnet_ping icmp -"; do
            set -- $r
            uci set "firewall.$1=rule"
            uci set "firewall.$1.name=wrt: $2 from the device network"
            uci set "firewall.$1.src=wr_tun"
            uci set "firewall.$1.src_ip=$net"
            uci set "firewall.$1.proto=$2"
            if [ "$3" = - ]; then uci set "firewall.$1.icmp_type=echo-request"; else uci set "firewall.$1.dest_port=$3"; fi
            uci set "firewall.$1.target=ACCEPT"
        done
        FW_CHANGED=1
    fi
    uci commit network
    fw_commit
    ubus call network reload
    active=$(cat "$DIR/active" 2>/dev/null || echo none)
    case " $CHANGED_TUNNELS " in *" $active "*) log "the tunnel in use ($active) changed: bringing it up again"; ifup "$active" ;; esac
    services
    log "tunnels:$wanted (wrt-ctl use <tunnel> brings one up)"
}

# lan_rule: what arrives from the LAN looks up wrt's table first (empty with no tunnel up:
# then the main table, where the kill switch decides). By incoming interface, not source
# address: the router's own replies to the LAN carry a LAN address too, and must stay home.
lan_rule() {
    [ "$(uci -q get network.wr_lan.in)" = lan ] && [ -z "$(uci -q get network.wr_lan.src)" ] && return 0
    uci -q delete network.wr_lan || true
    uci set network.wr_lan=rule
    uci set network.wr_lan.in=lan
    uci set "network.wr_lan.lookup=$TABLE"
    uci set "network.wr_lan.priority=$TABLE"
    log "what arrives from the LAN looks up wrt's table $TABLE first"
}

# services: LuCI's System > Startup switches, and the hook that brings the tunnel in use
# back when the uplink comes up.
services() {
    put 755 /etc/init.d/wrt-tunnel <<'EOF'
#!/bin/sh /etc/rc.common
# wrt: the tunnel the LAN goes out through. LuCI's System > Startup: Start brings it up,
# Stop takes every tunnel down, Enable/Disable at boot. Which one: wrt-ctl use, or LuCI's page.
START=99
STOP=10
start() { /usr/local/sbin/wrt up; }
stop() { /usr/local/sbin/wrt down; }
EOF
    put 755 /etc/init.d/wrt-killswitch <<'EOF'
#!/bin/sh /etc/rc.common
# wrt: the kill switch. LuCI's System > Startup: Start turns it on (the LAN reaches the
# internet only through a tunnel), Stop turns it off. It keeps its state across reboots.
START=19
start() { /usr/local/sbin/wrt killswitch on; }
stop() { /usr/local/sbin/wrt killswitch off; }
shutdown() { :; }
EOF
    /etc/init.d/wrt-tunnel enabled || /etc/init.d/wrt-tunnel enable
    put 755 "$HOTPLUG" <<'EOF'
#!/bin/sh
# wrt: when an uplink comes up, the tunnel in use comes back if it's down (its endpoint may
# not have resolved at boot), unless wrt-tunnel is disabled.
[ "$ACTION" = ifup ] || exit 0
case "$INTERFACE" in wg_*|loopback|lan) exit 0 ;; esac
/etc/init.d/wrt-tunnel enabled || exit 0
a=$(cat /etc/wrt/active 2>/dev/null || echo none)
[ "$a" != none ] || exit 0
ubus call "network.interface.$a" status 2>/dev/null | grep -q '"up": true' || ifup "$a"
EOF
}

# --- check (reads only) ---

CLASHES=0
clash() { printf 'CLASH %s\n' "$*"; CLASHES=1; }
warn() { printf 'WARN  %s\n' "$*"; }
info() { printf 'INFO  %s\n' "$*"; }

do_check() {
    . /etc/openwrt_release
    major=${DISTRIB_RELEASE%%.*}
    if [ "${major:-0}" -ge 22 ] 2>/dev/null; then pass "OpenWrt $DISTRIB_RELEASE ($DISTRIB_TARGET)"
    else clash "OpenWrt ${DISTRIB_RELEASE:-?}: wrt needs 22.03 or later (fw4)"; fi
    if command -v apk >/dev/null; then info "packages: apk"; else info "packages: opkg"; fi
    [ -x /sbin/fw4 ] && pass "firewall: fw4" || clash "no fw4 (the nftables firewall): reflash a current release"
    [ "$(date +%Y)" -ge 2025 ] && pass "clock: $(date '+%Y-%m-%d %H:%M')" \
        || warn "the clock is at $(date +%Y-%m-%d) (no battery): init sets it, which the package lists need"
    info "free flash: $(df -k /overlay 2>/dev/null | awk 'NR == 2 {print $4}') KB, free memory: $(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo) MB"
    missing=""
    for p in wireguard-tools kmod-wireguard; do pkg_has "$p" || missing="$missing $p"; done
    [ "${WANT_WIFI:-}" != 1 ] || for p in travelmate curl; do pkg_has "$p" || missing="$missing $p"; done
    if [ -n "$missing" ]; then info "init installs:$missing"; else pass "packages there"; fi
    has_proto wireguard && pass "netifd has WireGuard" || info "netifd hasn't WireGuard yet: init restarts the network once"
    uci -q get network.lan >/dev/null && pass "LAN $(uci -q get network.lan.ipaddr)" || clash "no lan interface: wrt routes a LAN"
    uci -q show firewall | grep -q "\.name='wan'" && pass "firewall zone wan" || clash "no wan firewall zone: wrt's bypass and kill switch use it"
    paths=$(uci -q show firewall | awk -F'[.=]' '/^firewall\.[^.]*=(forwarding|rule)$/ {print $2}' | while read -r s; do
        [ "${s#wr_}" = "$s" ] || continue
        [ "$(uci -q get "firewall.$s.src")" = lan ] && [ "$(uci -q get "firewall.$s.dest")" = wan ] && echo "$s"
    done | tr '\n' ' ')
    [ -z "$paths" ] || info "the router's own LAN-to-wan paths: $paths(the kill switch switches them off, undo puts them back)"
    for s in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)\.proto='wireguard'$/\1/p"); do
        case "$s" in
            wg_*) if tunnels | grep -qx "$s"; then info "wrt's tunnel $s"; continue; fi
                  takes=""
                  for pr in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)=wireguard_$s\$/\1/p"); do
                      [ "$(uci -q get "network.$pr.route_allowed_ips")" = 1 ] || continue
                      uci -q get "network.$pr.allowed_ips" | tr ' ' '\n' | grep -qx '0.0.0.0/0' && takes=1
                  done
                  if [ -n "$takes" ]; then clash "WireGuard $s isn't wrt's, takes the default route, and has a name wrt's tunnels use: retire or rename it"
                  else info "WireGuard $s (not wrt's): doesn't take the default route"; fi ;;
            *) takes=""
               for pr in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)=wireguard_$s\$/\1/p"); do
                   [ "$(uci -q get "network.$pr.route_allowed_ips")" = 1 ] || continue
                   uci -q get "network.$pr.allowed_ips" | tr ' ' '\n' | grep -qx '0.0.0.0/0' && takes=1
               done
               if [ -z "$takes" ]; then info "WireGuard $s (not wrt's): doesn't take the default route"
               elif [ "$(uci -q get "network.$s.auto")" = 0 ]; then info "WireGuard $s (not wrt's): takes the default route, off at boot"
               else warn "WireGuard $s (not wrt's) takes the default route and comes up at boot: with a wrt tunnel up too, they'd fight over it (set it auto 0)"; fi ;;
        esac
    done
    others=$(owrt_wifi_foreign | awk '{printf "%s%s", s, $0; s = ", "}')
    [ -z "$others" ] || info "the router's own Wi-Fi stations: $others (with wrt's Wi-Fi, Travelmate switches them on and off)"
    [ "$CLASHES" = 0 ] && pass "nothing clashes with wrt"
    return "$CLASHES"
}

# --- undo ---

do_undo() {
    [ ! -x "$HELPER" ] || "$HELPER" down 2>/dev/null || true
    for t in $(tunnels); do
        uci -q delete "network.$t" || true
        uci -q delete "network.${t}_peer" || true
    done
    uci -q delete network.wr_lan || true
    uci commit network
    # The router's own LAN-to-wan paths as they were before the kill switch.
    if [ -f "$DIR/lan-wan-was" ]; then
        while read -r s was; do
            uci -q get "firewall.$s" >/dev/null || continue
            if [ "$was" = - ]; then uci -q delete "firewall.$s.enabled" || true; else uci set "firewall.$s.enabled=$was"; fi
            log "firewall $s as it was"
        done < "$DIR/lan-wan-was"
    fi
    for s in wr_tun_zone wr_fwd_lan wr_bypass wr_devnet_ssh wr_devnet_ping wr_fwd_up_tun; do uci -q delete "firewall.$s" || true; done
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    for x in wrt-tunnel wrt-killswitch; do [ ! -x "/etc/init.d/$x" ] || { "/etc/init.d/$x" disable; rm -f "/etc/init.d/$x"; }; done
    rm -f "${HOTPLUG:?}" "${HELPER:?}" /usr/local/sbin/wrt-status /www/luci-static/resources/view/wrt.js \
          /usr/share/luci/menu.d/luci-app-wrt.json /usr/share/rpcd/acl.d/luci-app-wrt.json
    rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache "${DIR:?}/tunnels" "$DIR/active" "$DIR/lan-wan-was"
    [ ! -x /etc/init.d/rpcd ] || /etc/init.d/rpcd reload
    ubus call network reload
    ! uci -q get firewall.wr_up_zone >/dev/null || log "kept: wrt's Wi-Fi uplink (wr_up; wifi remove all takes it)"
    log "undone"
}

main() {
    set -eu
    umask 077
    [ "$(id -u)" = 0 ] || die "run as root"
    : "${WIFI_SSID:=}" "${WIFI_PSK:=}" "${WIFI_LIST:=}" "${TUNNELS:=}" "${WANT_WIFI:=}"
    step="${1:-}"; [ $# -gt 0 ] && shift
    case "$step" in
        check) do_check ;;
        init) do_init ;;
        sync) do_sync ;;
        status) helper status ;;
        use) helper use "${1:-}" ;;
        killswitch) helper killswitch "${1:-}" ;;
        wifi-list) owrt_wifi_list ;;
        wifi-add) owrt_wifi_add ;;
        wifi-sync) owrt_wifi_sync ;;
        wifi-remove) owrt_wifi_remove ;;
        wifi-foreign) owrt_wifi_foreign ;;
        undo) do_undo ;;
        *) die "unknown step '$step' (see the top of router.sh)" ;;
    esac
}

main "$@" < /dev/null
