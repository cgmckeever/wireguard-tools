# puck-openwrt.sh: puck.sh's target for OpenWrt (22.03 or later): apk or opkg, uci,
# netifd's WireGuard interfaces, fw4, procd, Travelmate for Wi-Fi. The functions
# puck-lib.sh lists.
#
# tunnel-puck changes only what's its own, by name: the interfaces it names
# (wggw<n>, wgrtun<n>, ...) and their peers (<interface>_peer), and uci sections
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
    # LuCI, when the router has it: its pages for WireGuard interfaces and for Travelmate.
    [ ! -d /www/luci-static ] || pkg_add luci-proto-wireguard luci-app-travelmate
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
    # LuCI's System > Startup: tunnel-puck (Start/Stop its links and jumps; Enable/Disable
    # them at boot) and tunnel-puck-port (Start: the port is the uplink; Stop: the LAN).
    # Its interfaces don't start on their own (auto 0): the service brings them up.
    put 755 /etc/init.d/tunnel-puck <<'EOF'
#!/bin/sh /etc/rc.common
# tunnel-puck: its links and jumps. LuCI's System > Startup: Start/Stop them, Enable/Disable at boot.
START=99
STOP=10
links() { for f in /etc/wireguard/wggw*.conf /etc/wireguard/wgrtun*.conf; do [ -e "$f" ] && basename "$f" .conf; done; }
start() {
	rm -f /var/run/tunnel-puck.stopped
	for i in $(links); do ifup "$i"; done
	logger -t tunnel-puck "started: $(links | tr '\n' ' ')"
}
stop() {
	touch /var/run/tunnel-puck.stopped
	for i in $(links); do ifdown "$i"; done
	logger -t tunnel-puck "stopped"
}
EOF
    put 755 /etc/init.d/tunnel-puck-port <<'EOF'
#!/bin/sh /etc/rc.common
# tunnel-puck: the ethernet port. LuCI's System > Startup: Start makes it the uplink, Stop puts
# it back in the LAN (it stays as it was set across reboots: Enable isn't needed).
START=19
start() { /usr/local/sbin/tunnel-puck-port wan; }
stop() { /usr/local/sbin/tunnel-puck-port lan; }
shutdown() { :; }    # not at power-off: the port keeps its role
EOF
    [ -f /var/run/tunnel-puck.stopped ] || /etc/init.d/tunnel-puck enable
    # Each exit follows its interface up and down, and the uplink when it changes; a
    # link that couldn't start (no network yet at boot) tries again when one comes up,
    # unless tunnel-puck is stopped or disabled.
    put 755 "$HOTPLUG" <<'EOF'
#!/bin/sh
# tunnel-puck: exits follow their interfaces, and the uplink (puck-openwrt.sh).
EXIT=/usr/local/sbin/tunnel-puck-exit
case "$INTERFACE" in
    wggw*|wgrtun*)
        mode=$(sed -n 's|^PostUp = .*tunnel-puck-exit up %i \([a-z+]*\)$|\1|p' "/etc/wireguard/$INTERFACE.conf" 2>/dev/null | head -n 1)
        [ -n "$mode" ] || exit 0
        case "$ACTION" in
            ifup) "$EXIT" up "$INTERFACE" "$mode" 2>&1 | logger -t tunnel-puck-exit ;;
            ifdown) "$EXIT" down "$INTERFACE" 2>&1 | logger -t tunnel-puck-exit ;;
        esac ;;
    *)
        case "$ACTION" in ifup|ifdown|ifupdate) "$EXIT" refresh 2>&1 | logger -t tunnel-puck-exit ;; esac
        [ "$ACTION" = ifup ] || exit 0
        [ ! -e /var/run/tunnel-puck.stopped ] && /etc/init.d/tunnel-puck enabled || exit 0
        for f in /etc/wireguard/wggw*.conf /etc/wireguard/wgrtun*.conf; do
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
    uci set "network.$i.auto=0"                 # the tunnel-puck service brings it up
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
# Travelmate's own way: one uplink network that every station is on (the router's, as
# wwan, if it has one; else tunnel-puck's tpk_wwan, zone tpk_up), and a list of uplinks
# it picks from (travelmate.tpk_up_<n>_<radio>, one per network in wifi.conf and radio).
# A station the router already has for that network is used as it is; tunnel-puck makes
# one (wireless.tpk_sta_<n>_<radio>) only where there's none. Travelmate switches each
# station on while it uses it and off otherwise, so the others show in LuCI, disabled;
# STATIONS_WAS notes how each of the router's own was, for wifi remove all.

STATIONS_WAS=/etc/tunnel-puck/stations-was
STATIONS_OFF=/etc/tunnel-puck/stations-off      # stations set aside before 2026-11-28: put back

target_has_wifi() { [ -x /etc/init.d/travelmate ]; }
need_trm() { target_has_wifi || die "Wi-Fi needs Travelmate (tpk-ctl init installs it)"; }

# stations: every Wi-Fi station, "<section>:<ssid>"; radios: the radios.
stations() {
    uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.mode='sta'$/\1/p" | while read -r s; do
        printf '%s:%s\n' "$s" "$(uci -q get "wireless.$s.ssid")"
    done
}
radios() { uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)=wifi-device$/\1/p"; }
# connected: the network each station is on now, "<ssid>:<device>".
connected() {
    iwinfo 2>/dev/null | awk '/ESSID:/ {d = $1; s = $0; sub(/.*ESSID: "/, "", s); sub(/".*/, "", s)}
        /Mode: Client/ {print s ":" d}'
}
# station_on <radio> <ssid>: the station for that network on that radio, if any: the
# router's own first, then tunnel-puck's.
station_on() {
    for x in $(target_wifi_foreign | cut -d' ' -f1) $(stations | cut -d: -f1 | grep '^tpk_sta_'); do
        [ "$(uci -q get "wireless.$x.device")" = "$1" ] && [ "$(uci -q get "wireless.$x.ssid")" = "$2" ] && { echo "$x"; return 0; }
    done
    return 0
}
# uplinks: tunnel-puck's uplink entries, "<section>:<ssid>".
uplinks() {
    uci -q show travelmate | sed -n "s/^travelmate\.\(tpk_up_[^.]*\)=uplink$/\1/p" | while read -r u; do
        printf '%s:%s\n' "$u" "$(uci -q get "travelmate.$u.ssid")"
    done
}

target_wifi_names() { stations | cut -d: -f2- | awk '!seen[$0]++' | awk '{printf "%s%s", s, $0; s = ", "}'; }

target_wifi_list() {
    need_trm
    up=$(uplink) now=$(connected) mine=$(uplinks | cut -d: -f2-)
    printf 'uplink now: %s\n' "$up"
    list=$(stations | cut -d: -f2- | awk '!seen[$0]++')
    if [ -z "$list" ]; then echo "saved Wi-Fi: none (the puck uses ethernet only)"; return 0; fi
    echo "saved Wi-Fi (Travelmate joins the listed ones in range; ethernet wins when both work):"
    printf '%s\n' "$list" | while IFS= read -r n; do
        d=$(printf '%s\n' "$now" | awk -F: -v n="$n" '$1 == n {print $2; exit}')
        note=""; printf '%s\n' "$mine" | grep -qxF -- "$n" || note="  (not in the list: Travelmate keeps it off)"
        if [ -z "$d" ]; then echo "  $n$note"; elif [ "$d" = "$up" ]; then echo "  $n  (connected: the uplink)$note"
        else echo "  $n  (connected)$note"; fi
    done
}

# target_wifi_foreign: the router's own stations, which Travelmate takes charge of (tpk-ctl asks first).
target_wifi_foreign() { stations | awk -F: 'index($1, "tpk_sta_") != 1 {print $1 " (" substr($0, length($1) + 2) ")"}'; }

# stations_back_aside: stations an older tunnel-puck set aside (saved, then removed), back.
stations_back_aside() {
    [ -f "$STATIONS_OFF" ] || return 0
    while IFS= read -r line; do
        eval "uci set $line"
        case "$line" in *=wifi-iface) x=${line%%=*}; log "Wi-Fi station ${x#wireless.} back from being set aside" ;; esac
    done < "$STATIONS_OFF"
    rm -f "${STATIONS_OFF:?}"
}

# uplink_net: Travelmate's uplink network: the one the router's own stations are on; else
# the one chosen before; else tunnel-puck's tpk_wwan, made with its zone.
uplink_net() {
    for x in $(target_wifi_foreign | cut -d' ' -f1); do
        n=$(uci -q get "wireless.$x.network" || true)
        [ -z "$n" ] || ! uci -q get "network.$n" >/dev/null || { echo "$n"; return 0; }
    done
    n=$(uci -q get travelmate.global.trm_iface || true)
    if [ -n "$n" ] && uci -q get "network.$n" >/dev/null && [ "$(uci -q get travelmate.global.trm_enabled)" = 1 ]; then echo "$n"; return 0; fi
    if ! uci -q get network.tpk_wwan >/dev/null; then
        uci set network.tpk_wwan=interface
        uci set network.tpk_wwan.proto=dhcp
        uci set network.tpk_wwan.metric=600     # behind a wired uplink when both work
        uci commit network
    fi
    port_helper zone tpk_wwan >&2
    /etc/init.d/firewall reload >/dev/null 2>&1
    echo tpk_wwan
}

# wifi_base: Travelmate on, on its uplink network; how the router's own stations were, noted once.
wifi_base() {
    stations_back_aside
    if [ ! -f "$STATIONS_WAS" ]; then
        mkdir -p "${STATIONS_WAS%/*}"
        for x in $(target_wifi_foreign | cut -d' ' -f1); do echo "$x $(uci -q get "wireless.$x.disabled" || echo -)"; done > "$STATIONS_WAS"
    fi
    UPNET=$(uplink_net)
    uci set travelmate.global.trm_enabled=1
    uci set "travelmate.global.trm_iface=$UPNET"
    uci set travelmate.global.trm_captive=0
    uci commit travelmate
    [ "$UPNET" = tpk_wwan ] || log "Travelmate's uplink network: $UPNET (the router's own)"
    if [ "$UPNET" != tpk_wwan ] && uci -q get network.tpk_wwan >/dev/null; then
        uci delete network.tpk_wwan; uci commit network                  # tunnel-puck's own, not needed now
        if uci -q get firewall.tpk_up_zone.network | tr ' ' '\n' | grep -qx tpk_wwan; then
            uci del_list firewall.tpk_up_zone.network=tpk_wwan; uci commit firewall
        fi
    fi
}

# wifi_entry <n> <ssid> <password or empty>: on each radio, the router's station for it
# (as it is) or tunnel-puck's tpk_sta_<n>_<radio>, and the uplink entry tpk_up_<n>_<radio>.
wifi_entry() {
    case "$2" in *"
"*|'') die "a network name can't be empty or hold a line break" ;; esac
    for r in $(radios); do
        x=$(station_on "$r" "$2")
        case "$x" in
            ''|tpk_sta_*)
                x="tpk_sta_$1_$r"
                uci set "wireless.$x=wifi-iface"
                uci set "wireless.$x.device=$r"
                uci set "wireless.$x.mode=sta"
                uci set "wireless.$x.network=$UPNET"
                uci set "wireless.$x.ssid=$2"
                if [ -n "$3" ]; then uci set "wireless.$x.encryption=sae-mixed"; uci set "wireless.$x.key=$3"
                else uci set "wireless.$x.encryption=none"; fi
                uci set "wireless.$x.disabled=1" ;;        # Travelmate turns on the one it uses
            *) log "Wi-Fi '$2' on $r: the router's own station $x, as it is"
               ! uci -q get "wireless.tpk_sta_$1_$r" >/dev/null || uci delete "wireless.tpk_sta_$1_$r" ;;    # no duplicate
        esac
        u="tpk_up_$1_$r"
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

# wifi_off: none of tunnel-puck's uplinks left: Travelmate off, the router's own stations
# as they were, tunnel-puck's uplink network gone.
wifi_off() {
    if [ -f "$STATIONS_WAS" ]; then
        while read -r x was; do
            uci -q get "wireless.$x" >/dev/null || continue
            if [ "$was" = - ]; then uci -q delete "wireless.$x.disabled" || true; else uci set "wireless.$x.disabled=$was"; fi
            log "Wi-Fi station $x as it was"
        done < "$STATIONS_WAS"
        rm -f "${STATIONS_WAS:?}"
    fi
    uci set travelmate.global.trm_enabled=0
    uci commit travelmate
    uci commit wireless
    /etc/init.d/travelmate stop >/dev/null 2>&1 || true
    /etc/init.d/travelmate disable
    ( sleep 1; wifi reload ) </dev/null >/dev/null 2>&1 &
    log "Wi-Fi restarts in a second, without Travelmate"
}

next_entry() { uplinks | sed -n 's/^tpk_up_\([0-9]*\)_.*/\1/p' | sort -n | tail -n 1 | awk '{print $1 + 1} END {if (!NR) print 1}'; }

target_wifi_add() {
    need_trm; need WIFI_SSID
    wifi_base
    n=$(uplinks | awk -F: -v x="$WIFI_SSID" 'substr($0, length($1) + 2) == x {sub(/^tpk_up_/, "", $1); sub(/_.*/, "", $1); print $1; exit}')
    [ -n "$n" ] || n=$(next_entry)
    wifi_entry "$n" "$WIFI_SSID" "$WIFI_PSK"
    WIFI_PSK=""
    wifi_apply
    log "saved Wi-Fi '$WIFI_SSID': the puck joins it when it's in range (ethernet still wins when both work)"
}

# target_wifi_sync: tunnel-puck's uplinks become WIFI_LIST. Its own stations for networks
# no longer listed go, unless one is the uplink right now; the router's own stay.
target_wifi_sync() {
    need_trm
    wifi_base
    for u in $(uplinks | cut -d: -f1); do uci delete "travelmate.$u"; done
    up=$(uplink) now=$(connected) n=1 keep=""
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        wifi_entry "$n" "${line%%::*}" "${line#*::}"
        keep="$keep
${line%%::*}"
        log "Wi-Fi '${line%%::*}': uplink $n"
        n=$((n + 1))
    done <<EOF
$WIFI_LIST
EOF
    WIFI_LIST=""
    while IFS=: read -r x ssid; do
        case "$x" in tpk_sta_*) ;; *) continue ;; esac
        printf '%s\n' "$keep" | grep -qxF -- "$ssid" && continue
        d=$(printf '%s\n' "$now" | awk -F: -v v="$ssid" '$1 == v {print $2; exit}')
        if [ -n "$d" ] && [ "$d" = "$up" ]; then
            log "kept Wi-Fi '$ssid', not in the list, because it's the puck's uplink right now: plug in ethernet and sync again"
            continue
        fi
        uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x, not in the list)"
    done <<EOF
$(stations)
EOF
    wifi_apply
}

target_wifi_remove() {
    need_trm; need WIFI_SSID
    up=$(uplink) now=$(connected) found=""
    while IFS=: read -r u ssid; do
        [ -n "$u" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$ssid" = "$WIFI_SSID" ] || continue
        d=$(printf '%s\n' "$now" | awk -F: -v v="$ssid" '$1 == v {print $2; exit}')
        if [ -n "$d" ] && [ "$d" = "$up" ] && [ "$WIFI_SSID" != all ]; then
            die "'$ssid' is the puck's uplink right now: plug in ethernet first, then run this again"
        fi
        found="$found $u"
    done <<EOF
$(uplinks)
EOF
    [ -n "$found" ] || { log "no Wi-Fi of tunnel-puck's named '$WIFI_SSID' (tpk-ctl wifi lists them)"; return 0; }
    for u in $found; do
        ssid=$(uci -q get "travelmate.$u.ssid"); x="tpk_sta_${u#tpk_up_}"
        uci delete "travelmate.$u"
        if uci -q get "wireless.$x" >/dev/null; then uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x)"
        else log "Wi-Fi '$ssid' off Travelmate's list (the router's own station stays)"; fi
    done
    uci commit travelmate
    if [ -z "$(uplinks)" ]; then wifi_off; return 0; fi
    wifi_apply
}

# --- the ethernet port: the router's LAN, or the uplink (Phase 4) ---
#
# tunnel-puck-port (installed by tpk-ctl, beside tunnel-puck-exit) does it, so LuCI's
# System > Startup (tunnel-puck-port: Start = the uplink, Stop = the LAN) and tpk-ctl
# port run the same code. PORT_SAVED is its note of the LAN bridge's ports.
PORT_HELPER=/usr/local/sbin/tunnel-puck-port
PORT_SAVED=/etc/tunnel-puck/port-lan

port_helper() { [ -x "$PORT_HELPER" ] || die "$PORT_HELPER is missing (tpk-ctl link installs it)"; "$PORT_HELPER" "$@"; }
target_port() { port_helper ${1:+"$1"}; }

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
            wggw*|wgrtun*) ours_if "$s" || clash "network.$s isn't tunnel-puck's, but tunnel-puck needs that name: rename it" ;;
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
    [ -z "$others" ] || info "the router's own Wi-Fi stations: $others (with tunnel-puck's Wi-Fi, Travelmate switches them on and off; wifi remove all puts them as they were)"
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
    [ ! -f "$PORT_SAVED" ] || port_helper lan
    for x in tunnel-puck tunnel-puck-port; do
        [ ! -x "/etc/init.d/$x" ] || { "/etc/init.d/$x" disable; rm -f "/etc/init.d/$x"; }
    done
    rm -f "${PORT_HELPER:?}" /usr/local/sbin/tunnel-puck-status /www/luci-static/resources/view/tunnel-puck.js \
          /usr/share/luci/menu.d/luci-app-tunnel-puck.json /usr/share/rpcd/acl.d/luci-app-tunnel-puck.json
    rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache
    [ ! -x /etc/init.d/rpcd ] || /etc/init.d/rpcd reload    # LuCI's tunnel-puck page gone from its menu
    rm -f "${HOTPLUG:?}" "${SYSCTL:?}"
    # The links' zone goes; tunnel-puck's Wi-Fi uplink (tpk_up) stays with the Wi-Fi.
    for s in tpk_fwd_wan tpk_fwd_up tpk_zone; do uci -q delete "firewall.$s" || true; done
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    nft delete table inet tunnel_puck 2>/dev/null || true
    ! uci -q get network.tpk_wwan >/dev/null || log "kept: tunnel-puck's Wi-Fi (tpk_sta_*, tpk_wwan; wifi remove all takes it)"
}
