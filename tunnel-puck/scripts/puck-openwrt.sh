# puck-openwrt.sh: puck.sh's target for OpenWrt (22.03 or later): apk or opkg, uci,
# netifd's WireGuard interfaces, fw4, procd, Travelmate for Wi-Fi. The functions
# puck-lib.sh lists.
#
# tunnel-puck changes only what's its own, by name: the interfaces it names
# (wgpk<n>, wgrtun<n>, ...) and their peers (<interface>_peer), and uci sections
# named tpk_* (firewall tpk_zone, tpk_up, tpk_fwd_*; network tpk_wwan; wireless
# tpk_sta_*). Everything else is read, never written. Each interface's
# /etc/wireguard/<interface>.conf stays the description of it (as on Debian);
# target_wg_apply turns it into netifd's settings.

HOTPLUG=/etc/hotplug.d/iface/90-tunnel-puck
SYSCTL=/etc/sysctl.d/99-tunnel-puck.conf

# --- packages and the clock ---

# sync_clock: apk refuses its package lists while the clock is at the image's build
# date (a router without a battery starts there), so set it first.
sync_clock() {
    ntpd -n -q -p pool.ntp.org >/dev/null 2>&1 || log "couldn't reach pool.ntp.org for the time (no internet yet?)"
}

pkg_has() {
    if command -v apk >/dev/null; then apk info -e "$1" >/dev/null 2>&1
    else opkg status "$1" 2>/dev/null | grep -q '^Status:.* installed'; fi
}

# pkg_add <package>...: install the ones that are missing.
pkg_add() {
    missing=""
    for p in "$@"; do pkg_has "$p" || missing="$missing $p"; done
    [ -n "$missing" ] || return 0
    sync_clock
    log "installing$missing"
    if command -v apk >/dev/null; then
        apk update >/dev/null && apk add $missing >/dev/null || die "apk add$missing failed"
    else
        opkg update >/dev/null && opkg install $missing >/dev/null || die "opkg install$missing failed"
    fi
}

# has_proto <name>: netifd has that protocol's handler (it reads them when it starts).
has_proto() { ubus call network get_proto_handlers 2>/dev/null | grep -q "\"$1\": {"; }

target_init() {
    pkg_add curl travelmate wireguard-tools kmod-wireguard
    # LuCI, when the router has it, shows the WireGuard interfaces with its protocol page.
    [ ! -d /www/luci-static ] || pkg_add luci-proto-wireguard
    if [ -n "$CF_TOKEN" ]; then
        die "no cloudflared on an OpenWrt puck (too big for most routers): empty SSH_CLOUDFLARE in its puck.conf"
    fi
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

# --- the firewall: tunnel-puck's own zones ---

# fw_zone <section> <name> <masq>: a zone of tunnel-puck's, if it isn't there.
fw_zone() {
    uci -q get "firewall.$1" >/dev/null && return 0
    uci set "firewall.$1=zone"
    uci set "firewall.$1.name=$2"
    uci set "firewall.$1.input=$3"
    uci set "firewall.$1.output=ACCEPT"
    uci set "firewall.$1.forward=REJECT"
    [ "$2" != tpk_up ] || { uci set "firewall.$1.masq=1"; uci set "firewall.$1.mtu_fix=1"; }
    FW_CHANGED=1
}

# fw_forward <section> <from> <to>
fw_forward() {
    uci -q get "firewall.$1" >/dev/null && return 0
    uci set "firewall.$1=forwarding"
    uci set "firewall.$1.src=$2"
    uci set "firewall.$1.dest=$3"
    FW_CHANGED=1
}

fw_commit() {
    [ "${FW_CHANGED:-0}" = 1 ] || return 0
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    FW_CHANGED=0
}

target_link_setup() {
    pkg_add wireguard-tools kmod-wireguard
    has_proto wireguard || die "netifd doesn't have WireGuard yet: run tpk-ctl init (it restarts the network once), then this again"
    if [ "$(sysctl -n net.ipv4.ip_forward)" != 1 ]; then
        printf 'net.ipv4.ip_forward=1\n' | put 644 "$SYSCTL"
        sysctl -p "$SYSCTL" >/dev/null
    fi
    # The links and jumps: from the gateway in (the link, the jumps' ports), and on to
    # the uplink (wan; tpk_up with tunnel-puck's own Wi-Fi uplink).
    fw_zone tpk_zone tpk ACCEPT
    fw_forward tpk_fwd_wan tpk wan
    fw_commit
    # Each exit follows its interface up and down, and the uplink when it changes; a
    # link that couldn't start (no network yet at boot) tries again when one comes up.
    put 755 "$HOTPLUG" <<'EOF'
#!/bin/sh
# tunnel-puck: exits follow their interfaces, and the uplink (puck-openwrt.sh).
EXIT=/usr/local/sbin/tunnel-puck-exit
case "$INTERFACE" in
    wgpk*|wgrtun*)
        mode=$(sed -n 's|^PostUp = .*tunnel-puck-exit up %i \([a-z+]*\)$|\1|p' "/etc/wireguard/$INTERFACE.conf" 2>/dev/null | head -n 1)
        [ -n "$mode" ] || exit 0
        case "$ACTION" in
            ifup) "$EXIT" up "$INTERFACE" "$mode" 2>&1 | logger -t tunnel-puck-exit ;;
            ifdown) "$EXIT" down "$INTERFACE" 2>&1 | logger -t tunnel-puck-exit ;;
        esac ;;
    *)
        case "$ACTION" in ifup|ifdown|ifupdate) "$EXIT" refresh 2>&1 | logger -t tunnel-puck-exit ;; esac
        [ "$ACTION" = ifup ] || exit 0
        for f in /etc/wireguard/wgpk*.conf /etc/wireguard/wgrtun*.conf; do
            [ -e "$f" ] || continue
            i=$(basename "$f" .conf)
            ubus call "network.interface.$i" status 2>/dev/null | grep -q '"up": true' || ifup "$i"
        done ;;
esac
EOF
}

# --- the interfaces: /etc/wireguard/<if>.conf, in netifd's words ---

conf_value() { sed -n "s/^$2 = //p" "$WG/$1.conf" | head -n 1; }    # <if> <key>: the first value
is_up() { ubus call "network.interface.$1" status 2>/dev/null | grep -q '"up": true'; }

target_wg_apply() {
    i="$1" p="$1_peer"
    before=$(uci -q show "network.$i"; uci -q show "network.$p" || true)
    uci -q delete "network.$i" || true
    uci -q delete "network.$p" || true
    uci set "network.$i=interface"
    uci set "network.$i.proto=wireguard"
    uci set "network.$i.private_key=$(cat "$WG/$i.key")"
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
    after=$(uci -q show "network.$i"; uci -q show "network.$p" || true)
    uci commit network
    if ! uci -q get firewall.tpk_zone.network | tr ' ' '\n' | grep -qx "$i"; then
        uci add_list "firewall.tpk_zone.network=$i"; FW_CHANGED=1
    fi
    fw_commit
    ubus call network reload
    if [ "$before" != "$after" ] || [ "$CHANGED" = 1 ] || ! is_up "$i"; then ifup "$i"; fi
}

target_wg_ensure() { is_up "$1" || ifup "$1"; }

# target_wg_restart <if>: the hotplug hook redoes its exit as it comes back up, a
# moment after ifup: wait (10s at most) for the exit to note the new mode, then say it.
target_wg_restart() {
    ifdown "$1"; ifup "$1"
    want=$(current_mode "$1") n=0
    while [ "$n" -lt 10 ] && [ "$(cut -d' ' -f3 "/run/tunnel-puck-exit.$1" 2>/dev/null)" != "$want" ]; do
        sleep 1; n=$((n + 1))
    done
    logread | grep 'tunnel-puck-exit:' | tail -n 1 >&2 || true
}

target_wg_down() {
    ! uci -q get "network.$1" >/dev/null || ifdown "$1" >/dev/null 2>&1 || true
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

# --- Wi-Fi, through Travelmate ---
#
# tunnel-puck's networks are wireless.tpk_sta_<n>_<radio>, one per network and radio,
# in wifi.conf's order (Travelmate tries them top first), on tunnel-puck's own uplink
# network tpk_wwan (firewall zone tpk_up). Networks saved another way are listed, and
# left alone.

target_has_wifi() { [ -x /etc/init.d/travelmate ]; }
need_trm() { target_has_wifi || die "Wi-Fi needs Travelmate (tpk-ctl init installs it)"; }

# stations: every Wi-Fi station saved, "<section>:<ssid>", tunnel-puck's and others'.
# ours <ssid>: tunnel-puck's sections for that network (matched as text, not a pattern).
stations() {
    uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.mode='sta'$/\1/p" | while read -r s; do
        printf '%s:%s\n' "$s" "$(uci -q get "wireless.$s.ssid")"
    done
}
# connected: the stations' device and the network each is on now, "<ssid>:<device>".
connected() {
    iwinfo 2>/dev/null | awk '/ESSID:/ {d = $1; s = $0; sub(/.*ESSID: "/, "", s); sub(/".*/, "", s)}
        /Mode: Client/ {print s ":" d}'
}
ours() { stations | awk -F: -v n="$1" 'index($1, "tpk_sta_") == 1 && substr($0, length($1) + 2) == n {print $1}'; }
radios() { uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)=wifi-device$/\1/p"; }

target_wifi_names() { stations | cut -d: -f2- | awk '!seen[$0]++' | awk '{printf "%s%s", s, $0; s = ", "}'; }

target_wifi_list() {
    need_trm
    up=$(uplink) now=$(connected)
    printf 'uplink now: %s\n' "$up"
    list=$(stations | cut -d: -f2- | awk '!seen[$0]++')
    if [ -z "$list" ]; then echo "saved Wi-Fi: none (the puck uses ethernet only)"; return 0; fi
    echo "saved Wi-Fi (the puck joins any of these in range; ethernet wins when both work):"
    printf '%s\n' "$list" | while IFS= read -r n; do
        d=$(printf '%s\n' "$now" | awk -F: -v n="$n" '$1 == n {print $2; exit}')
        mine=""; [ -n "$(ours "$n")" ] || mine="  (not tunnel-puck's)"
        if [ -z "$d" ]; then echo "  $n$mine"; elif [ "$d" = "$up" ]; then echo "  $n  (connected: the uplink)$mine"
        else echo "  $n  (connected)$mine"; fi
    done
}

# The stations tunnel-puck didn't make: Travelmate takes charge of every station on the
# router, turns back on one that's switched off, and can't tell two for the same network
# apart. So with tunnel-puck's Wi-Fi on they're set aside: each saved whole (its uci
# settings, key included) in STATIONS_OFF, mode 600, then removed. wifi remove all puts
# them back as they were.
STATIONS_OFF=/etc/tunnel-puck/stations-off

# target_wifi_foreign: those stations, one "<section> (<ssid>)" a line (tpk-ctl asks first).
target_wifi_foreign() { stations | awk -F: 'index($1, "tpk_sta_") != 1 {print $1 " (" substr($0, length($1) + 2) ")"}'; }

stations_aside() {
    for s in $(target_wifi_foreign | cut -d' ' -f1); do
        mkdir -p "${STATIONS_OFF%/*}"
        ( umask 077; uci show "wireless.$s" >> "$STATIONS_OFF" )
        log "set aside Wi-Fi station $s ($(uci -q get "wireless.$s.ssid")): Travelmate runs the Wi-Fi now (wifi remove all puts it back)"
        uci delete "wireless.$s"
    done
}

# stations_back: what stations_aside saved, put back (uci show's lines are uci set's
# arguments, quoted for sh).
stations_back() {
    [ -f "$STATIONS_OFF" ] || return 0
    while IFS= read -r line; do
        eval "uci set $line"
        case "$line" in *=wifi-iface) s=${line%%=*}; log "Wi-Fi station ${s#wireless.} back as it was" ;; esac
    done < "$STATIONS_OFF"
    rm -f "${STATIONS_OFF:?}"
}

# wifi_base: tunnel-puck's uplink network and zone, and Travelmate set to use them.
wifi_base() {
    if ! uci -q get network.tpk_wwan >/dev/null; then
        uci set network.tpk_wwan=interface
        uci set network.tpk_wwan.proto=dhcp
        uci set network.tpk_wwan.metric=600     # behind a wired uplink when both work
        uci commit network
    fi
    fw_zone tpk_up_zone tpk_up REJECT
    if ! uci -q get firewall.tpk_up_zone.network | tr ' ' '\n' | grep -qx tpk_wwan; then
        uci add_list firewall.tpk_up_zone.network=tpk_wwan; FW_CHANGED=1
    fi
    fw_forward tpk_fwd_up tpk tpk_up
    fw_forward tpk_fwd_lan_up lan tpk_up
    fw_commit
    uci set travelmate.global.trm_enabled=1
    uci set travelmate.global.trm_iface=tpk_wwan
    uci set travelmate.global.trm_captive=0
    uci commit travelmate
    stations_aside
}

# wifi_station <n> <ssid> <password or empty>: tpk_sta_<n>_<radio> on each radio.
wifi_station() {
    case "$2" in *"
"*|'') die "a network name can't be empty or hold a line break" ;; esac
    for r in $(radios); do
        s="tpk_sta_$1_$r"
        uci set "wireless.$s=wifi-iface"
        uci set "wireless.$s.device=$r"
        uci set "wireless.$s.mode=sta"
        uci set "wireless.$s.network=tpk_wwan"
        uci set "wireless.$s.ssid=$2"
        if [ -n "$3" ]; then uci set "wireless.$s.encryption=sae-mixed"; uci set "wireless.$s.key=$3"
        else uci set "wireless.$s.encryption=none"; fi
        uci set "wireless.$s.disabled=1"         # Travelmate turns on the one it uses
        u="tpk_up_$1_$r"                          # and lists it as an uplink of its own
        uci set "travelmate.$u=uplink"
        uci set "travelmate.$u.device=$r"
        uci set "travelmate.$u.ssid=$2"
        uci set "travelmate.$u.enabled=1"
    done
    uci commit travelmate
}

# wifi_apply: commit, then Wi-Fi and Travelmate restart a second later, detached: the
# ssh session this runs in may be over that Wi-Fi.
wifi_apply() {
    uci commit wireless
    /etc/init.d/travelmate enable
    ( sleep 1; wifi reload; /etc/init.d/travelmate restart ) </dev/null >/dev/null 2>&1 &
    log "Wi-Fi and Travelmate restart in a second (a session over Wi-Fi may drop for a moment)"
}

next_station() { stations | sed -n 's/^tpk_sta_\([0-9]*\)_.*/\1/p' | sort -n | tail -n 1 | awk '{print $1 + 1} END {if (!NR) print 1}'; }

target_wifi_add() {
    need_trm; need WIFI_SSID
    wifi_base
    n=$(ours "$WIFI_SSID" | sed -n 's/^tpk_sta_\([0-9]*\)_.*/\1/p' | head -n 1)
    if [ -z "$n" ]; then
        n=$(next_station)
    fi
    wifi_station "$n" "$WIFI_SSID" "$WIFI_PSK"
    WIFI_PSK=""
    wifi_apply
    log "saved Wi-Fi '$WIFI_SSID': the puck joins it when it's in range (ethernet still wins when both work)"
}

# target_wifi_sync: tunnel-puck's networks become WIFI_LIST, in its order. Others are
# left alone (listed by wifi list); one of ours this would remove is kept while it's
# the uplink.
target_wifi_sync() {
    need_trm
    wifi_base
    up=$(uplink) now=$(connected) n=1 keep=""
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        wifi_station "$n" "${line%%::*}" "${line#*::}"
        keep="$keep ${line%%::*}"
        log "Wi-Fi '${line%%::*}': number $n"
        n=$((n + 1))
    done <<EOF
$WIFI_LIST
EOF
    WIFI_LIST=""
    while IFS=: read -r s ssid; do
        case "$s" in tpk_sta_*) ;; *) continue ;; esac
        num=$(printf '%s\n' "$s" | sed 's/^tpk_sta_\([0-9]*\)_.*/\1/')
        [ "$num" -ge "$n" ] || continue
        d=$(printf '%s\n' "$now" | awk -F: -v x="$ssid" '$1 == x {print $2; exit}')
        if [ -n "$d" ] && [ "$d" = "$up" ]; then
            log "kept Wi-Fi '$ssid', not in the list, because it's the puck's uplink right now: plug in ethernet and sync again"
            continue
        fi
        uci delete "wireless.$s"; uci -q delete "travelmate.tpk_up_${s#tpk_sta_}" || true
        log "removed Wi-Fi '$ssid' ($s, not in the list)"
    done <<EOF
$(stations)
EOF
    wifi_apply
}

target_wifi_remove() {
    need_trm; need WIFI_SSID
    up=$(uplink) now=$(connected) found=""
    while IFS=: read -r s ssid; do
        [ -n "$s" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$ssid" = "$WIFI_SSID" ] || continue
        case "$s" in tpk_sta_*) ;; *) log "'$ssid' ($s) isn't tunnel-puck's: left as it is"; continue ;; esac
        d=$(printf '%s\n' "$now" | awk -F: -v x="$ssid" '$1 == x {print $2; exit}')
        # The uplink isn't taken away, unless it's all of them and the stations set aside
        # come back in their place.
        if [ -n "$d" ] && [ "$d" = "$up" ] && ! { [ "$WIFI_SSID" = all ] && [ -s "$STATIONS_OFF" ]; }; then
            die "'$ssid' is the puck's uplink right now: plug in ethernet first, then run this again"
        fi
        found="$found $s"
    done <<EOF
$(stations)
EOF
    [ -n "$found" ] || { log "no saved Wi-Fi of tunnel-puck's named '$WIFI_SSID' (tpk-ctl wifi lists them)"; return 0; }
    for s in $found; do
        log "removed Wi-Fi '$(uci -q get "wireless.$s.ssid")' ($s)"
        uci delete "wireless.$s"; uci -q delete "travelmate.tpk_up_${s#tpk_sta_}" || true
    done
    if [ -z "$(stations | grep '^tpk_sta_')" ]; then
        # None of tunnel-puck's left: the router's own Wi-Fi back, without Travelmate.
        stations_back
        uci set travelmate.global.trm_enabled=0
        uci commit travelmate
        uci commit wireless
        /etc/init.d/travelmate stop >/dev/null 2>&1 || true
        /etc/init.d/travelmate disable
        ( sleep 1; wifi reload ) </dev/null >/dev/null 2>&1 &
        log "Wi-Fi restarts in a second, without Travelmate"
        return 0
    fi
    wifi_apply
}

# --- the ethernet port: the router's LAN, or the uplink (Phase 4) ---
#
# A travel router's one port is in the LAN bridge (br-lan). port wan takes it out, noting
# the bridge's ports in PORT_SAVED, and makes it tunnel-puck's uplink tpk_wan (DHCP,
# zone tpk_up, metric 100: ahead of the Wi-Fi's 600). port lan puts the bridge back as it
# was. Applied two seconds later, detached: the cable may be this very session.
PORT_SAVED=/etc/tunnel-puck/port-lan

lan_bridge() { uci show network | sed -n "s/^network\.\([^.]*\)\.name='br-lan'$/\1/p" | head -n 1; }

port_apply() {
    uci commit network
    fw_commit
    ( sleep 2; ubus call network reload; /etc/init.d/firewall reload ) </dev/null >/dev/null 2>&1 &
    log "the network changes in two seconds (a session over that cable ends)"
}

port_lan() {
    [ -f "$PORT_SAVED" ] || { log "the port is the LAN's already"; return 0; }
    read -r b ports < "$PORT_SAVED"
    uci set "network.$b.ports=$ports"
    uci -q delete network.tpk_wan || true
    if uci -q get firewall.tpk_up_zone.network | tr ' ' '\n' | grep -qx tpk_wan; then
        uci del_list firewall.tpk_up_zone.network=tpk_wan; FW_CHANGED=1
    fi
    rm -f "${PORT_SAVED:?}"
    port_apply
    log "the port ($ports) is in the LAN again"
}

target_port() {
    case "${1:-}" in
        '') if [ -f "$PORT_SAVED" ]; then echo "PORT=wan"; else echo "PORT=lan"; fi ;;
        wan)
            if [ -f "$PORT_SAVED" ]; then log "the port is the uplink already"; return 0; fi
            b=$(lan_bridge)
            [ -n "$b" ] || die "no br-lan bridge to take the port from"
            ports=$(uci -q get "network.$b.ports" || true)
            [ -n "$ports" ] || die "br-lan has no ports to move"
            set -- $ports
            mkdir -p "${PORT_SAVED%/*}"
            echo "$b $ports" > "$PORT_SAVED"
            uci -q delete "network.$b.ports" || true
            uci set network.tpk_wan=interface
            uci set network.tpk_wan.proto=dhcp
            uci set "network.tpk_wan.device=$1"
            uci set network.tpk_wan.metric=100
            fw_zone tpk_up_zone tpk_up REJECT
            uci add_list firewall.tpk_up_zone.network=tpk_wan; FW_CHANGED=1
            fw_forward tpk_fwd_up tpk tpk_up
            port_apply
            log "the port ($1) is the uplink now, by DHCP; port lan puts it back in the LAN" ;;
        lan) port_lan ;;
        *) die "port [wan|lan]" ;;
    esac
}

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
            wgpk*|wgrtun*) ours_if "$s" || clash "network.$s isn't tunnel-puck's, but tunnel-puck needs that name: rename it" ;;
            *) [ "$(uci -q get "network.$s.proto")" = wireguard ] || continue
               [ "$(uci -q get "network.$s.auto")" != 0 ] || { info "WireGuard $s: off at boot (auto 0)"; continue; }
               takes=""
               for pr in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)=wireguard_$s\$/\1/p"); do
                   [ "$(uci -q get "network.$pr.route_allowed_ips")" = 1 ] || continue
                   uci -q get "network.$pr.allowed_ips" | tr ' ' '\n' | grep -qx '0.0.0.0/0' && takes=1
               done
               if [ -n "$takes" ]; then
                   clash "WireGuard $s comes up at boot and may take the default route: the puck's exit traffic would go into it (set it auto 0, or route_allowed_ips 0)"
               else info "WireGuard $s: not tunnel-puck's, no default route"; fi ;;
        esac
    done
    others=$(target_wifi_foreign | awk '{printf "%s%s", s, $0; s = ", "}')
    [ -z "$others" ] || info "Wi-Fi stations tunnel-puck didn't make: $others (wifi sync sets them aside, and wifi remove all puts them back)"
    foreign_up=$(uci -q show travelmate | sed -n "s/^travelmate\.\([^.=]*\)=uplink$/\1/p" | grep -v '^tpk_up_' | tr '\n' ' ')
    [ -z "$foreign_up" ] || warn "Travelmate has uplinks tunnel-puck didn't make: $foreign_up"
    if [ -f "$PORT_SAVED" ]; then info "the ethernet port is the uplink (port lan puts it back in the LAN)"
    else info "the ethernet port is in the LAN (port wan makes it the uplink: Phase 4)"; fi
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
    [ ! -f "$PORT_SAVED" ] || port_lan
    rm -f "${HOTPLUG:?}" "${SYSCTL:?}"
    # The links' zone goes; tunnel-puck's Wi-Fi uplink (tpk_up) stays with the Wi-Fi.
    for s in tpk_fwd_wan tpk_fwd_up tpk_zone; do uci -q delete "firewall.$s" || true; done
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    nft delete table inet tunnel_puck 2>/dev/null || true
    ! uci -q get network.tpk_wwan >/dev/null || log "kept: tunnel-puck's Wi-Fi (tpk_sta_*, tpk_wwan; wifi remove all takes it)"
}
