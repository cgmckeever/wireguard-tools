# openwrt-lib.sh: what OpenWrt targets share (tunnel-puck's puck-openwrt.sh, and wrt's
# router script): packages and the clock, netifd's protocols, firewall helpers, and Wi-Fi
# through Travelmate. Streamed by tpk-ctl and wrt-ctl ahead of the target's own script,
# which defines first: log, die, need, put and uplink, and these names of its own:
#   OWN       its uci prefix (tpk, wr) for its own sections; the box's Wi-Fi is W's (owrt),
#             whichever tool writes it
#   OWNER     its name in messages (tunnel-puck, wrt); CTL, its command (tpk-ctl, wrt-ctl)
#   THING     what the router is to it (puck, router); OWN_DIR, its notes (/etc/tunnel-puck)

W=owrt                  # the box's Wi-Fi names, whichever tool writes them (not OWN)
WDIR=/etc/owrt          # and its Wi-Fi notes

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

# --- the firewall: helpers for the owner's own zones ---

# fw_zone <section> <name> <input>: a zone of the owner's, if it isn't there.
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

# The router's wan zone: where an uplink network a tool makes goes (as Travelmate puts its
# own trm_wwan), so everything that forwards to wan reaches every uplink. The one change
# to a section that isn't the tool's: an entry in its network list, taken out again.
wan_zone() {
    for z in $(uci -q show firewall | sed -n "s/^firewall\.\([^.=]*\)=zone$/\1/p"); do
        [ "$(uci -q get "firewall.$z.name")" = wan ] && { echo "$z"; return 0; }
    done
    return 0
}

# owrt_uplink_in|owrt_uplink_out <network>: in or out of the wan zone's networks.
# (Shell variables are global: each function here keeps its own names, wz and uz, so one
# calling another can't change what the caller deletes.)
owrt_uplink_in() {
    wz=$(wan_zone); [ -n "$wz" ] || die "no wan firewall zone to put the uplink $1 in"
    uci -q get "firewall.$wz.network" | tr ' ' '\n' | grep -qx "$1" && return 0
    uci add_list "firewall.$wz.network=$1"; uci commit firewall; /etc/init.d/firewall reload >/dev/null 2>&1
}
owrt_uplink_out() {
    wz=$(wan_zone); [ -n "$wz" ] || return 0
    uci -q get "firewall.$wz.network" | tr ' ' '\n' | grep -qx "$1" || return 0
    uci del_list "firewall.$wz.network=$1"; uci commit firewall; /etc/init.d/firewall reload >/dev/null 2>&1
}

# owrt_uplink_migrate: an older tool's own uplink zone (${OWN}_up): its networks into wan,
# and the zone and the tool's forwardings and rules to or from it gone.
owrt_uplink_migrate() {
    um=${1:-$OWN}                                   # whose: tpk or wr (default: the caller's)
    uz=${um}_up_zone
    uci -q get "firewall.$uz" >/dev/null || return 0
    for un in $(uci -q get "firewall.$uz.network" || true); do
        uci -q get "network.$un" >/dev/null && owrt_uplink_in "$un"   # adopt renames tpk_wwan/wr_wwan later, with it
    done
    for ux in $(uci -q show firewall | awk -F'[.=]' -v o="${um}_" '$3 ~ /^(forwarding|rule)$/ && index($2, o) == 1 {print $2}'); do
        [ "$(uci -q get "firewall.$ux.src")" != "${um}_up" ] && [ "$(uci -q get "firewall.$ux.dest")" != "${um}_up" ] || uci delete "firewall.$ux"
    done
    case "$uz" in tpk_up_zone|wr_up_zone) uci delete "firewall.$uz" ;; *) die "owrt_uplink_migrate: won't delete $uz" ;; esac
    uci commit firewall; /etc/init.d/firewall reload >/dev/null 2>&1
    log "an older tool's own uplink zone ${um}_up gone: its networks are in wan now"
}

# owrt_takes_default <interface>: a WireGuard interface that takes the default route: an
# enabled peer with the whole internet (/0, or the halves 0.0.0.0/1 + 128.0.0.0/1, and
# IPv6's) and its routes allowed, into the main table (not one with an ip4table of its
# own). The wrt helper keeps a copy (rivals): it's installed on its own.
owrt_takes_default() {
    [ -z "$(uci -q get "network.$1.ip4table")" ] || return 1
    for td in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)=wireguard_$1\$/\1/p"); do
        [ "$(uci -q get "network.$td.route_allowed_ips")" = 1 ] && [ "$(uci -q get "network.$td.disabled")" != 1 ] || continue
        uci -q get "network.$td.allowed_ips" | tr ' ' '\n' \
            | grep -qxE '0\.0\.0\.0/0|::/0|0\.0\.0\.0/1|128\.0\.0\.0/1|::/1|8000::/1' && return 0
    done
    return 1
}

fw_commit() {
    [ "${FW_CHANGED:-0}" = 1 ] || return 0
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    FW_CHANGED=0
}

# --- Wi-Fi, through Travelmate ---
#
# Travelmate's own way: one uplink network that every station is on (the router's, as
# wwan, if it has one; else ${W}_wwan, in the wan zone), and a list of uplinks it picks
# from (travelmate.${W}_up_<n>_<radio>, one per network in wifi.conf and radio). A station
# the router already has for that network is used as it is; one is made
# (wireless.${W}_sta_<n>_<radio>) only where there's none. The names are the box's, not
# a tool's (W, WDIR): tunnel-puck and wrt sync the same wifi.conf to the same result. Travelmate switches each
# station on while it uses it and off otherwise, so the others show in LuCI, disabled;
# STATIONS_WAS notes how each of the router's own was, for wifi remove all.

# notes: STATIONS_WAS, how the router's own stations were (/etc/owrt: the box's, whichever
# tool); STATIONS_OFF, stations an older tunnel-puck set aside, put back (its OWN_DIR, set
# after this file is read, so worked out when used).
notes() { STATIONS_WAS="$WDIR/stations-was" STATIONS_OFF="${OWN_DIR:?}/stations-off"; }

owrt_has_wifi() { [ -x /etc/init.d/travelmate ]; }
need_trm() { owrt_has_wifi || die "Wi-Fi needs Travelmate (${CTL} init installs it)"; }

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
# router's own first, then the box's.
station_on() {
    for x in $(owrt_wifi_foreign | cut -d' ' -f1) $(stations | cut -d: -f1 | grep "^${W}_sta_"); do
        [ "$(uci -q get "wireless.$x.device")" = "$1" ] && [ "$(uci -q get "wireless.$x.ssid")" = "$2" ] && { echo "$x"; return 0; }
    done
    return 0
}
# uplinks: the box's uplink entries, "<section>:<ssid>".
# (Read-only steps run before adopt, so an older tool's tpk_up_/wr_up_ count too.)
uplinks() {
    uci -q show travelmate | awk -F'[.=]' -v w="${W}_up_" '$3 == "uplink" && (index($2, w) == 1 || $2 ~ /^(tpk|wr)_up_[0-9]/) {print $2}' | while read -r u; do
        printf '%s:%s\n' "$u" "$(uci -q get "travelmate.$u.ssid")"
    done
}

owrt_wifi_names() { stations | cut -d: -f2- | awk '!seen[$0]++' | awk '{printf "%s%s", s, $0; s = ", "}'; }

owrt_wifi_list() {
    need_trm
    up=$(uplink) now=$(connected) mine=$(uplinks | cut -d: -f2-)
    printf 'uplink now: %s\n' "$up"
    list=$(stations | cut -d: -f2- | awk '!seen[$0]++')
    if [ -z "$list" ]; then echo "saved Wi-Fi: none (the ${THING} uses ethernet only)"; return 0; fi
    echo "saved Wi-Fi (Travelmate joins the listed ones in range; ethernet wins when both work):"
    printf '%s\n' "$list" | while IFS= read -r n; do
        d=$(printf '%s\n' "$now" | awk -F: -v n="$n" '$1 == n {print $2; exit}')
        note=""; printf '%s\n' "$mine" | grep -qxF -- "$n" || note="  (not in the list: Travelmate keeps it off)"
        if [ -z "$d" ]; then echo "  $n$note"; elif [ "$d" = "$up" ]; then echo "  $n  (connected: the uplink)$note"
        else echo "  $n  (connected)$note"; fi
    done
}

# owrt_wifi_foreign: the router's own stations, which Travelmate takes charge of (${CTL} asks first).
owrt_wifi_foreign() {
    stations | awk -F: -v own="${W}_sta_" 'index($1, own) != 1 && $1 !~ /^(tpk|wr)_sta_[0-9]/ {
        print $1 " (" substr($0, length($1) + 2) ")"}'
}

# owrt_wifi_adopt: an older tool's own Wi-Fi names (tpk_*, wr_*: Travelmate's uplinks, the
# stations, the uplink network, the notes) become the box's (${W}_*, $WDIR). An uplink and
# its station share a number (owrt_wifi_remove pairs them), so each old number moves as a
# whole, to a fresh number if the box already has that one; wifi sync tidies duplicates.
owrt_wifi_adopt() {
    oc=""
    for op in tpk wr; do
        onums=$(uci -q show travelmate | awk -F'[.=]' -v p="${op}_up_" '$3 == "uplink" && index($2, p) == 1 {print $2}' \
            | sed -n "s/^${op}_up_\([0-9]*\)_.*/\1/p" | sort -un)
        for on in $onums; do
            if uci -q show travelmate | grep -q "^travelmate\.${W}_up_${on}_[^.=]*=uplink"; then om=$(next_entry); else om=$on; fi
            for os_ in $(uci -q show travelmate | sed -n "s/^travelmate\.\(${op}_up_${on}_[^.=]*\)=uplink\$/\1/p"); do
                uci rename "travelmate.$os_=${W}_up_${om}_${os_#"${op}_up_${on}_"}"
            done
            for os_ in $(uci -q show wireless | sed -n "s/^wireless\.\(${op}_sta_${on}_[^.=]*\)=wifi-iface\$/\1/p"); do
                uci rename "wireless.$os_=${W}_sta_${om}_${os_#"${op}_sta_${on}_"}"
            done
            oc=1
        done
        for os_ in $(uci -q show wireless | sed -n "s/^wireless\.\(${op}_sta_[0-9][^.=]*\)=wifi-iface\$/\1/p"); do
            # A station with no uplink entry (sync keeps one that's the uplink right now): the
            # box's too, at a fresh number; sync's own rules decide what becomes of it.
            uci rename "wireless.$os_=${W}_sta_$(next_entry)_${os_#"${op}_sta_"*_}"; oc=1
        done
        if uci -q get "network.${op}_wwan" >/dev/null; then
            [ -n "$(wan_zone)" ] || die "no wan firewall zone for the Wi-Fi uplink: nothing was changed"
            if uci -q get "network.${W}_wwan" >/dev/null; then uci delete "network.${op}_wwan"
            else uci rename "network.${op}_wwan=${W}_wwan"; fi
            for ox in $(uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.network='${op}_wwan'\$/\1/p"); do
                uci set "wireless.$ox.network=${W}_wwan"
            done
            [ "$(uci -q get travelmate.global.trm_iface)" != "${op}_wwan" ] || uci set "travelmate.global.trm_iface=${W}_wwan"
            uci commit network; uci commit wireless; uci commit travelmate
            owrt_uplink_out "${op}_wwan"
            owrt_uplink_in "${W}_wwan"
            oc=1
        fi
        owrt_uplink_migrate "$op"
    done
    # The notes on the router's own stations: the older is how they were before either tool.
    for od in /etc/tunnel-puck /etc/wrt; do
        [ -f "$od/stations-was" ] || continue
        mkdir -p "$WDIR"
        if [ ! -f "$WDIR/stations-was" ] || [ "$od/stations-was" -ot "$WDIR/stations-was" ]; then
            mv "$od/stations-was" "$WDIR/stations-was"
        else rm -f "$od/stations-was"; fi
    done
    [ -n "$oc" ] || return 0
    uci commit travelmate; uci commit wireless
    log "Wi-Fi: an older tunnel-puck's or wrt's names are the box's now (${W}_*), whichever tool syncs it"
}

# stations_back_aside: stations an older ${OWNER} set aside (saved, then removed), back.
stations_back_aside() {
    notes
    [ -f "$STATIONS_OFF" ] || return 0
    while IFS= read -r line; do
        eval "uci set $line"
        case "$line" in *=wifi-iface) x=${line%%=*}; log "Wi-Fi station ${x#wireless.} back from being set aside" ;; esac
    done < "$STATIONS_OFF"
    rm -f "${STATIONS_OFF:?}"
}

# uplink_net: Travelmate's uplink network: the one the router's own stations are on; else
# the one chosen before; else the box's ${W}_wwan, in the wan zone.
uplink_net() {
    for x in $(owrt_wifi_foreign | cut -d' ' -f1); do
        n=$(uci -q get "wireless.$x.network" || true)
        [ -z "$n" ] || ! uci -q get "network.$n" >/dev/null || { echo "$n"; return 0; }
    done
    n=$(uci -q get travelmate.global.trm_iface || true)
    if [ -n "$n" ] && uci -q get "network.$n" >/dev/null && [ "$(uci -q get travelmate.global.trm_enabled)" = 1 ]; then echo "$n"; return 0; fi
    if ! uci -q get network.${W}_wwan >/dev/null; then
        uci set network.${W}_wwan=interface
        uci set network.${W}_wwan.proto=dhcp
        uci set network.${W}_wwan.metric=600     # behind a wired uplink when both work
        uci commit network
    fi
    owrt_uplink_in "${W}_wwan" >&2
    echo ${W}_wwan
}

# wifi_base: Travelmate on, on its uplink network; how the router's own stations were, noted once.
wifi_base() {
    notes
    owrt_wifi_adopt                  # an older tool's names and its uplink zone
    stations_back_aside
    if [ ! -f "$STATIONS_WAS" ]; then
        mkdir -p "${STATIONS_WAS%/*}"
        for x in $(owrt_wifi_foreign | cut -d' ' -f1); do echo "$x $(uci -q get "wireless.$x.disabled" || echo -)"; done > "$STATIONS_WAS"
    fi
    UPNET=$(uplink_net)
    for wx in $(uci -q show wireless | sed -n "s/^wireless\.\(${W}_sta_[^.=]*\)=wifi-iface\$/\1/p"); do
        [ "$(uci -q get "wireless.$wx.network")" = "$UPNET" ] || uci set "wireless.$wx.network=$UPNET"
    done
    uci set travelmate.global.trm_enabled=1
    uci set "travelmate.global.trm_iface=$UPNET"
    uci set travelmate.global.trm_captive=0
    uci commit travelmate
    [ "$UPNET" = ${W}_wwan ] || log "Travelmate's uplink network: $UPNET (the router's own)"
    [ "$UPNET" = ${W}_wwan ] || uplink_net_gone      # the box's own, not needed now
}

# wifi_entry <n> <ssid> <password or empty>: on each radio, the router's station for it
# (as it is) or the box's ${W}_sta_<n>_<radio>, and the uplink entry ${W}_up_<n>_<radio>.
wifi_entry() {
    case "$2" in *"
"*|'') die "a network name can't be empty or hold a line break" ;; esac
    for r in $(radios); do
        x=$(station_on "$r" "$2")
        case "$x" in
            ''|${W}_sta_*)
                # One station of the box's per network and radio: another number's goes.
                for dup in $(stations | awk -F: -v w="${W}_sta_" -v s="$2" 'index($1, w) == 1 && substr($0, length($1) + 2) == s {print $1}'); do
                    [ "$dup" = "${W}_sta_$1_$r" ] || [ "$(uci -q get "wireless.$dup.device")" != "$r" ] || uci delete "wireless.$dup"
                done
                x="${W}_sta_$1_$r"
                uci set "wireless.$x=wifi-iface"
                uci set "wireless.$x.device=$r"
                uci set "wireless.$x.mode=sta"
                uci set "wireless.$x.network=$UPNET"
                uci set "wireless.$x.ssid=$2"
                if [ -n "$3" ]; then uci set "wireless.$x.encryption=sae-mixed"; uci set "wireless.$x.key=$3"
                else uci set "wireless.$x.encryption=none"; fi
                uci set "wireless.$x.disabled=1" ;;        # Travelmate turns on the one it uses
            *) log "Wi-Fi '$2' on $r: the router's own station $x, as it is"
               ! uci -q get "wireless.${W}_sta_$1_$r" >/dev/null || uci delete "wireless.${W}_sta_$1_$r" ;;    # no duplicate
        esac
        u="${W}_up_$1_$r"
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

# uplink_net_gone: the box's own uplink network ${W}_wwan gone, and out of the wan zone.
uplink_net_gone() {
    owrt_uplink_migrate
    owrt_uplink_out ${W}_wwan
    uci -q get network.${W}_wwan >/dev/null || return 0
    uci delete network.${W}_wwan; uci commit network
    log "the box's Wi-Fi uplink network ${W}_wwan gone"
}

# wifi_off: none of the box's uplinks left: Travelmate off, the router's own stations
# as they were, the box's uplink network gone.
wifi_off() {
    notes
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
    uplink_net_gone
    ( sleep 1; wifi reload ) </dev/null >/dev/null 2>&1 &
    log "Wi-Fi restarts in a second, without Travelmate"
}

# owrt_wifi_bootstrap: no uplink yet, and a Wi-Fi list: the first network's station on by
# itself, without Travelmate (not installed yet: OpenWrt's own Wi-Fi client joins it), so
# init can reach the package lists. wifi sync later hands the same station,
# ${W}_sta_1_<radio>, to Travelmate. The router's own access points are left as they are.
owrt_wifi_bootstrap() {
    ip -4 route show default | grep -q . && return 0
    first=$(printf '%s\n' "${WIFI_LIST:-}" | grep -v '^#' | grep . | head -n 1)
    [ -n "$first" ] || return 0
    ssid=${first%%::*} pw=${first#*::}
    # A 2.4 GHz radio first: most networks have one, not all a 5 GHz one.
    r=$(for rr in $(radios); do
            b=$(uci -q get "wireless.$rr.band" || true); m=$(uci -q get "wireless.$rr.hwmode" || true)
            [ "$b" = 2g ] || case "$m" in (11b|11g|11ng|11bg*) b=2g ;; esac      # hwmode before 21.02
            [ "$b" = 2g ] && echo "$rr"
        done | head -n 1)
    [ -n "$r" ] || r=$(radios | head -n 1)
    [ -n "$r" ] || die "no uplink, and no Wi-Fi radio to join '$ssid' with: plug the wan port into a network"
    if [ "$(uci -q get "wireless.$r.disabled")" = 1 ]; then
        # Older releases ship the radio off, with an open access point "OpenWrt" on it:
        # keep any open access point off, then the radio on.
        for ap in $(uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.mode='ap'\$/\1/p"); do
            enc=$(uci -q get "wireless.$ap.encryption" || true)
            [ "$(uci -q get "wireless.$ap.device")" = "$r" ] && [ "${enc:-none}" = none ] || continue
            uci set "wireless.$ap.disabled=1"; log "kept the open access point $ap ($(uci -q get "wireless.$ap.ssid")) off"
        done
        uci set "wireless.$r.disabled=0"; log "radio $r on (it shipped off)"
    fi
    log "no uplink: joining Wi-Fi '$ssid' (wifi.conf's first) on $r, so init can download"
    UPNET=$(uplink_net)
    x="${W}_sta_1_$r"
    uci set "wireless.$x=wifi-iface"
    uci set "wireless.$x.device=$r"
    uci set "wireless.$x.mode=sta"
    uci set "wireless.$x.network=$UPNET"
    uci set "wireless.$x.ssid=$ssid"
    if [ -n "$pw" ]; then uci set "wireless.$x.encryption=sae-mixed"; uci set "wireless.$x.key=$pw"
    else uci set "wireless.$x.encryption=none"; fi
    uci set "wireless.$x.disabled=0"
    uci commit wireless
    wifi reload
    n=0
    while [ "$n" -lt 45 ] && ! ip -4 route show default | grep -q .; do sleep 2; n=$((n + 1)); done
    ip -4 route show default | grep -q . \
        || die "couldn't get online through Wi-Fi '$ssid' in 90s (its password in wifi.conf? in range?)"
    log "online through Wi-Fi '$ssid' ($(ip -4 route show default | awk '{print $5; exit}'))"
}

# next_entry: a number no uplink or station of the box has yet.
next_entry() {
    { uplinks | sed -n "s/^${W}_up_\\([0-9]*\\)_.*/\\1/p"; stations | sed -n "s/^${W}_sta_\\([0-9]*\\)_.*/\\1/p"; } \
        | sort -n | tail -n 1 | awk '{print $1 + 1} END {if (!NR) print 1}'
}

owrt_wifi_add() {
    need_trm; need WIFI_SSID
    wifi_base
    n=$(uplinks | awk -F: -v x="$WIFI_SSID" -v own="${W}_up_" 'substr($0, length($1) + 2) == x {$1 = substr($1, length(own) + 1); sub(/_.*/, "", $1); print $1; exit}')
    [ -n "$n" ] || n=$(next_entry)
    wifi_entry "$n" "$WIFI_SSID" "$WIFI_PSK"
    WIFI_PSK=""
    wifi_apply
    log "saved Wi-Fi '$WIFI_SSID': the ${THING} joins it when it's in range (ethernet still wins when both work)"
}

# owrt_wifi_sync: the box's uplinks become WIFI_LIST. Its own stations for networks
# no longer listed go, unless one is the uplink right now; the router's own stay.
owrt_wifi_sync() {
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
        case "$x" in ${W}_sta_*) ;; *) continue ;; esac
        printf '%s\n' "$keep" | grep -qxF -- "$ssid" && continue
        d=$(printf '%s\n' "$now" | awk -F: -v v="$ssid" '$1 == v {print $2; exit}')
        if [ -n "$d" ] && [ "$d" = "$up" ]; then
            log "kept Wi-Fi '$ssid', not in the list, because it's the ${THING}'s uplink right now: plug in ethernet and sync again"
            continue
        fi
        uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x, not in the list)"
    done <<EOF
$(stations)
EOF
    wifi_apply
}

owrt_wifi_remove() {
    need_trm; need WIFI_SSID
    notes; owrt_wifi_adopt
    up=$(uplink) now=$(connected) found=""
    while IFS=: read -r u ssid; do
        [ -n "$u" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$ssid" = "$WIFI_SSID" ] || continue
        d=$(printf '%s\n' "$now" | awk -F: -v v="$ssid" '$1 == v {print $2; exit}')
        if [ -n "$d" ] && [ "$d" = "$up" ] && [ "$WIFI_SSID" != all ]; then
            die "'$ssid' is the ${THING}'s uplink right now: plug in ethernet first, then run this again"
        fi
        found="$found $u"
    done <<EOF
$(uplinks)
EOF
    [ -n "$found" ] || { log "no Wi-Fi named '$WIFI_SSID' in the box's list (${CTL} wifi lists them)"; return 0; }
    for u in $found; do
        ssid=$(uci -q get "travelmate.$u.ssid"); x="${W}_sta_${u#${W}_up_}"
        uci delete "travelmate.$u"
        if uci -q get "wireless.$x" >/dev/null; then uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x)"
        else log "Wi-Fi '$ssid' off Travelmate's list (the router's own station stays)"; fi
    done
    uci commit travelmate
    if [ -z "$(uplinks)" ]; then wifi_off; return 0; fi
    wifi_apply
}

