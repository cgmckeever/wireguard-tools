# openwrt-lib.sh: what OpenWrt targets share (tunnel-puck's puck-openwrt.sh, and wrt's
# router script): packages and the clock, netifd's protocols, firewall helpers, Wi-Fi
# through Travelmate, the ethernet port and the LAN's address. Streamed by tpk-ctl and wrt-ctl ahead of the
# target's own script, which defines first: log, die, need, put and uplink, and these names of its own:
#   OWN       its uci prefix (tpk, wr) for its own sections; the box's Wi-Fi is W's (owrt),
#             whichever tool writes it
#   OWNER     its name in messages (tunnel-puck, wrt); CTL, its command (tpk-ctl, wrt-ctl)
#   THING     what the router is to it (puck, router); OWN_DIR, its notes (/etc/tunnel-puck)

W=owrt                  # the box's Wi-Fi names, whichever tool writes them (not OWN)
WDIR=/etc/owrt          # and its Wi-Fi notes

# --- packages and the clock ---

# clock_behind <seconds>: the clock is more than that behind the computer running this step
# (CTL_NOW, its time in seconds as the step started: tpk-ctl and wrt-ctl send it).
clock_behind() { [ -n "${CTL_NOW:-}" ] && [ $((CTL_NOW - $(date +%s))) -gt "$1" ]; }

# sync_clock: apk refuses its package lists while the clock is at the image's build
# date (a router without a battery starts there), so set it first: forward to the
# computer's time, which needs no internet (one try at a time server right after joining
# Wi-Fi often fails), then exactly, from a time server if one answers.
sync_clock() {
    if clock_behind 60; then
        was=$(date '+%Y-%m-%d %H:%M')
        if date -u -s "@$CTL_NOW" >/dev/null 2>&1; then log "the clock was at $was: set from your computer's"
        else log "the clock is at $was, and couldn't be set from your computer's"; fi
    fi
    ntpd -n -q -p pool.ntp.org >/dev/null 2>&1 || log "couldn't reach pool.ntp.org for the time (no internet yet?)"
}

# check_clock: check's line on the clock (pass and warn are the target's).
check_clock() {
    if [ "$(date +%Y)" -lt 2025 ] || clock_behind 86400; then
        warn "the clock is at $(date +%Y-%m-%d), behind (no battery): init sets it, which the package lists need"
    else pass "clock: $(date '+%Y-%m-%d %H:%M')"; fi
}

pkg_has() {
    if command -v apk >/dev/null; then apk info -e "$1" >/dev/null 2>&1
    else opkg status "$1" 2>/dev/null | grep -q '^Status:.* installed'; fi
}

# pkg_install <package>...: one try, by the router's package manager.
pkg_install() {
    if command -v apk >/dev/null; then apk update >/dev/null && apk add "$@" >/dev/null
    else opkg update >/dev/null && opkg install "$@" >/dev/null; fi
}

# pkg_add <package>...: install the ones that are missing. Three tries, 20s apart: a
# Wi-Fi uplink can drop for that long while they download.
pkg_add() {
    missing=""
    for p in "$@"; do pkg_has "$p" || missing="$missing $p"; done
    [ -n "$missing" ] || return 0
    sync_clock
    log "installing$missing"
    tries=1
    # shellcheck disable=SC2086
    until pkg_install $missing; do
        [ "$tries" -lt 3 ] || die "installing$missing failed, $tries times (is the router online? free flash?)"
        tries=$((tries + 1))
        log "that failed (the uplink dropped for a moment?): try $tries of 3 in 20s"
        sleep 20
    done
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
# own). Its one home: wrt-ctl puts it into the wrt helper (which runs on its own) when it
# installs it, at its @takes_default@ line.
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
# What the box joins: the list (wifi.conf, sent as WIFI_LIST: "name::password" lines, most
# preferred first; one starting with ! is off: its station and entry are saved, the entry
# switched off, so Travelmate never joins it). The names are the box's, not a tool's (W, WDIR): tunnel-puck and wrt
# sync the same list to the same result.
#
# The pieces, and whose they are:
#   - the uplink network every station is on: the router's own (wwan, say) if it has one,
#     else the box's ${W}_wwan, in the wan zone;
#   - Travelmate's uplink list, which it joins from in order: the box's own entries,
#     travelmate.${W}_up_<n>_<radio> (n: the network's place in the list), one per listed
#     network and client radio;
#   - the stations those entries use: a station the router already has for that network on
#     that radio (the router's own: used as it is), else the box's own
#     wireless.${W}_sta_<n>_<radio>, made afresh each sync (no stale key or bssid from
#     another network that had that number).
# The router's own Travelmate entries and stations, for networks not in the list, are
# switched off while the box's list is in charge, and how each was is noted in $WDIR
# (stations-was, uplinks-was); wifi remove all puts them back. Its own entry for a listed
# network is used as it is (on), with no entry of the box's beside it: Travelmate pairs a
# station with the first entry for it, so a second would never be used.
#
# The steps, each from any state:
#   wifi sync    the box's entries and stations become the list (an empty list is refused:
#                wifi remove all is how to mean it). A station of the box's for a network
#                no longer listed goes, unless it's the uplink right now.
#   wifi add     one network more (or its password again), at the end of the list.
#   wifi remove  one network's entries and station of the box's; refused while it's the
#                uplink. all: every one of them, Travelmate off, the router's own as they
#                were (refused while the uplink is Wi-Fi of the box's list).
#   bootstrap    a bare box with no uplink: the list's first network on by itself, without
#                Travelmate, so init can download it; sync later hands the same station
#                (${W}_sta_1_<radio>) to Travelmate.
# Travelmate gives up on a network after 3 failed joins in a row: it writes the entry's
# enabled=0, for good (a bad five minutes of a hotel's Wi-Fi, and the box never joins it
# again). So an entry the list has on is marked, owrt_on=1, and a helper (WIFI_HELPER, from
# cron every 10 minutes) switches a marked one back on. One that's off in the list, or
# taken off it, has no mark and stays off. (Travelmate's own "revive" loses its count at a
# restart or reboot, then leaves the entry off, and stops after 3 rounds.)
# Passwords go into uci through uci batch's stdin (uci_secret), never a command line, and
# no file holds them but uci's own. A radio carrying the box's access points (ap.conf,
# below) isn't a client radio while another radio is left.

# notes: where the router's own stations and Travelmate entries are noted (the box's, /etc/owrt).
notes() { STATIONS_WAS="$WDIR/stations-was" UPLINKS_WAS="$WDIR/uplinks-was"; }

# uci_secret <option> <value>: an option through uci batch's stdin, quoted as uci export
# writes it ('\''): a password is never on a command line (where ps shows it), and a quote
# in it doesn't break the line.
uci_secret() {
    printf "set %s='%s'\n" "$1" "$(printf '%s' "$2" | sed "s/'/'\\\\''/g")" | uci batch >/dev/null
}

owrt_has_wifi() { [ -x /etc/init.d/travelmate ]; }
need_trm() { owrt_has_wifi || die "Wi-Fi needs Travelmate (${CTL} init installs it)"; }

# trm_pause: Travelmate stopped until this step ends. It commits /etc/config/wireless on its
# own while it scans and connects, whatever is staged there with it: a step's half-made
# station was saved that way, and the step's next uci set failed ("Invalid argument"). The
# connection it made stays up. Every step that edits the Wi-Fi settings starts with this;
# wifi_apply and ap_apply restart it, and however else the step ends, trm_unpause does (a box
# reached over that Wi-Fi must not be left without it), taking back what was staged if it failed.
TRM_PAUSED=0
trm_pause() {
    owrt_has_wifi && /etc/init.d/travelmate running >/dev/null 2>&1 || return 0
    TRM_PAUSED=1
    trap 'trm_unpause $?' EXIT
    trap 'exit 1' HUP INT TERM PIPE
    /etc/init.d/travelmate stop >/dev/null 2>&1 || true
}
trm_unpause() {
    [ "$TRM_PAUSED" = 1 ] || return 0
    TRM_PAUSED=0
    [ "$1" = 0 ] || { uci -q revert wireless; uci -q revert travelmate; } || true
    /etc/init.d/travelmate start </dev/null >/dev/null 2>&1 || true
}

# stations: every Wi-Fi station, "<section>:<ssid>"; radios: the radios.
stations() {
    uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.mode='sta'$/\1/p" | while read -r s; do
        printf '%s:%s\n' "$s" "$(uci -q get "wireless.$s.ssid")"
    done
}
radios() { uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)=wifi-device$/\1/p"; }
# connected: the network each station is on now, "<device>:<ssid>" (the device first: an
# SSID may hold a colon); on_now <ssid>: the device that's on it now, if any.
connected() {
    iwinfo 2>/dev/null | awk '/ESSID:/ {d = $1; s = $0; sub(/.*ESSID: "/, "", s); sub(/"[^"]*$/, "", s)}
        /Mode: Client/ {print d ":" s}'
}
# An SSID goes to awk through the environment, never -v (that takes backslash escapes: "Joe\Net"
# would never match, and the uplink would look like a station to delete).
on_now() { printf '%s\n' "$now" | V="$1" awk -F: 'substr($0, length($1) + 2) == ENVIRON["V"] {print $1; exit}'; }
# station_on <radio> <ssid>: the station for that network on that radio, if any: the
# router's own first, then the box's.
station_on() {
    for x in $(owrt_wifi_foreign | cut -d' ' -f1) $(stations | cut -d: -f1 | grep "^${W}_sta_"); do
        [ "$(uci -q get "wireless.$x.device")" = "$1" ] && [ "$(uci -q get "wireless.$x.ssid")" = "$2" ] && { echo "$x"; return 0; }
    done
    return 0
}
# trm_on <entry>: on as the list has it: switched on, or marked so (Travelmate gave up on
# it for now). trm_mark/trm_unmark: switched on with the mark; the mark gone.
trm_on() { [ "$(uci -q get "travelmate.$1.enabled")" != 0 ] || [ "$(uci -q get "travelmate.$1.owrt_on")" = 1 ]; }
trm_mark() { uci set "travelmate.$1.enabled=1"; uci set "travelmate.$1.owrt_on=1"; }
trm_unmark() { uci -q delete "travelmate.$1.owrt_on" || true; }

# wifi_helper: the helper that switches a marked entry back on, and its cron line.
# wifi_helper_gone: both away.
WIFI_HELPER=/usr/local/sbin/owrt-wifi
wifi_helper() {
    put 755 "$WIFI_HELPER" <<'EOF'
#!/bin/sh
# owrt-wifi: the networks the box's Wi-Fi list has on (marked owrt_on), switched back on in
# Travelmate, which switches one off for good after 3 failed joins. From cron, every 10
# minutes. To keep one off, take it off in the list (wifi off <name>), not in LuCI.
# (openwrt-lib.sh's wifi_helper)
[ "$(uci -q get travelmate.global.trm_enabled)" = 1 ] || exit 0
c=""
for u in $(uci -q show travelmate | sed -n "s/^travelmate\.\([^.=]*\)\.owrt_on='1'\$/\1/p"); do
    [ "$(uci -q get "travelmate.$u.enabled")" = 0 ] || continue
    uci set "travelmate.$u.enabled=1"; c=1
    logger -t owrt-wifi "Wi-Fi '$(uci -q get "travelmate.$u.ssid")': Travelmate had given up on it: on again" 2>/dev/null || true
done
[ -z "$c" ] || uci commit travelmate
EOF
    cron_line "$WIFI_HELPER" "*/10 * * * * $WIFI_HELPER"
    owrt_keep owrt-wifi "$WIFI_HELPER" /etc/crontabs/root
}
wifi_helper_gone() {
    cron_line "$WIFI_HELPER" ""
    rm -f "${WIFI_HELPER:?}" "${KEEP_DIR:?}/owrt-wifi"
}

# cron_line <word> <line, or empty>: root's one cron line holding <word> becomes <line>
# (empty: none), the others as they are, and cron restarts if that changed anything.
cron_line() {
    tab=/etc/crontabs/root
    [ "$(grep -F -- "$1" "$tab" 2>/dev/null || true)" != "$2" ] || return 0
    mkdir -p "${tab%/*}"
    { grep -vF -- "$1" "$tab" 2>/dev/null || true; [ -z "$2" ] || printf '%s\n' "$2"; } > "$tab.new"
    mv -f "$tab.new" "$tab"
    [ -z "$2" ] || /etc/init.d/cron enable
    /etc/init.d/cron restart >/dev/null 2>&1 || true
}

# uplinks: the box's uplink entries, "<section>:<ssid>".
# (Read-only steps run before adopt, so an older tool's tpk_up_/wr_up_ count too.)
uplinks() {
    uci -q show travelmate | awk -F'[.=]' -v w="${W}_up_" '$3 == "uplink" && (index($2, w) == 1 || $2 ~ /^(tpk|wr)_up_[0-9]/) {print $2}' | while read -r u; do
        printf '%s:%s\n' "$u" "$(uci -q get "travelmate.$u.ssid")"
    done
}

# trm_theirs: the router's own Travelmate entries (not the box's), as uci refers to them:
# "<ref> <device> <ssid>" lines (an entry's ref is @uplink[i] when it has no name).
trm_theirs() {
    uci -q show travelmate | sed -n "s/^travelmate\.\([^.=]*\)=uplink\$/\1/p" | while read -r u; do
        case "$u" in ${W}_up_*|tpk_up_[0-9]*|wr_up_[0-9]*) continue ;; esac
        printf '%s %s %s\n' "$u" "$(uci -q get "travelmate.$u.device")" "$(uci -q get "travelmate.$u.ssid")"
    done
}

owrt_wifi_names() { stations | cut -d: -f2- | awk '!seen[$0]++' | awk '{printf "%s%s", s, $0; s = ", "}'; }

owrt_wifi_list() {
    need_trm
    # The list's networks: the box's own entries, and the router's own it uses (on).
    up=$(uplink) now=$(connected)
    mine=$(uplinks | while IFS=: read -r u n; do ! trm_on "$u" || printf '%s\n' "$n"; done
           trm_theirs | while read -r u d n; do ! trm_on "$u" || printf '%s\n' "$n"; done)
    offs=$(uplinks | while IFS=: read -r u n; do trm_on "$u" || printf '%s\n' "$n"; done)
    printf 'uplink now: %s\n' "$up"
    list=$(stations | cut -d: -f2- | awk '!seen[$0]++')
    if [ -z "$list" ]; then echo "saved Wi-Fi: none (the ${THING} uses ethernet only)"; return 0; fi
    echo "saved Wi-Fi (Travelmate joins the listed ones in range; ethernet wins when both work):"
    printf '%s\n' "$list" | while IFS= read -r n; do
        d=$(on_now "$n")
        note=""
        if printf '%s\n' "$mine" | grep -qxF -- "$n"; then :
        elif printf '%s\n' "$offs" | grep -qxF -- "$n"; then note="  (off in the list: saved, never joined)"
        else note="  (not in the list: Travelmate keeps it off)"; fi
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
        # The older of the two notes is how the stations were (POSIX test has no -ot: find -newer).
        if [ ! -f "$WDIR/stations-was" ] || [ -n "$(find "$WDIR/stations-was" -newer "$od/stations-was" 2>/dev/null)" ]; then
            mv "$od/stations-was" "$WDIR/stations-was"
        else rm -f "$od/stations-was"; fi
    done
    [ -n "$oc" ] || return 0
    uci commit travelmate; uci commit wireless
    log "Wi-Fi: an older tunnel-puck's or wrt's names are the box's now (${W}_*), whichever tool syncs it"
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
        uci set network.${W}_wwan.metric=600     # ahead of the port at priority low (1000), behind it at high (10)
        uci commit network
    fi
    owrt_uplink_in "${W}_wwan" >&2
    echo ${W}_wwan
}

# wifi_base: Travelmate on, on its uplink network, with the box's list in charge: how the
# router's own stations and Travelmate entries were, noted once; its entries off (only the
# list's networks are joined, in its order).
wifi_base() {
    notes
    owrt_wifi_adopt                  # an older tool's names and its uplink zone
    mkdir -p "$WDIR"
    if [ ! -f "$STATIONS_WAS" ]; then
        for x in $(owrt_wifi_foreign | cut -d' ' -f1); do echo "$x $(uci -q get "wireless.$x.disabled" || echo -)"; done > "$STATIONS_WAS"
    fi
    if [ ! -f "$UPLINKS_WAS" ]; then
        # By device and network, not by @uplink[i]: the box's own entries move those numbers.
        trm_theirs | while read -r u d n; do printf '%s %s %s\n' "$(uci -q get "travelmate.$u.enabled" || echo -)" "$d" "$n"; done > "$UPLINKS_WAS"
    fi
    if [ "${WIFI_EXACT:-}" = 1 ]; then
        wifi_exact
    else
        trm_theirs | while read -r u d n; do
            trm_unmark "$u"
            [ "$(uci -q get "travelmate.$u.enabled")" = 0 ] && continue
            uci set "travelmate.$u.enabled=0"; log "Travelmate's own entry for '$n' ($d) off: the box's list decides what's joined"
        done
    fi
    UPNET=$(uplink_net)
    for wx in $(uci -q show wireless | sed -n "s/^wireless\.\(${W}_sta_[^.=]*\)=wifi-iface\$/\1/p"); do
        [ "$(uci -q get "wireless.$wx.network")" = "$UPNET" ] || uci set "wireless.$wx.network=$UPNET"
    done
    uci set travelmate.global.trm_enabled=1
    uci set "travelmate.global.trm_iface=$UPNET"
    # Captive portals (a hotel's sign-in page): Travelmate's handling, on unless wifi.conf
    # says captive=off (WIFI_CAPTIVE 0): it finds the portal and lets its name past dnsmasq's
    # rebind protection, so the sign-in page loads on a LAN device.
    uci set "travelmate.global.trm_captive=${WIFI_CAPTIVE:-1}"
    uci commit travelmate
    wifi_helper
    [ "$UPNET" = ${W}_wwan ] || log "Travelmate's uplink network: $UPNET (the router's own)"
    [ "$UPNET" = ${W}_wwan ] || uplink_net_gone      # the box's own, not needed now
}

# wifi_exact (wifi sync with WIFI_EXACT=1, wifi edit's sync, after the person kept any of the
# router's own networks in the list): the router's own Travelmate entries and stations go, so what the
# box has is the list, made afresh as the box's own. The station it's on right now stays (the
# uplink would drop): its network is used through it, as wifi_entry uses a router's own. With
# nothing of the router's left to put back, the notes of how they were go too.
wifi_exact() {
    up=$(uplink) now=$(connected)
    while read -r u d n; do
        [ -n "$u" ] || continue
        uci -q delete "travelmate.$u" || true; log "Travelmate's own entry for '$n' ($d): gone, the list has it now"
    done <<EOF
$(trm_theirs | sort -t'[' -k2,2nr)
EOF
    for x in $(owrt_wifi_foreign | cut -d' ' -f1); do
        sn=$(uci -q get "wireless.$x.ssid")
        if [ "$(on_now "$sn")" = "$up" ] && [ "$(uci -q get "wireless.$x.disabled")" != 1 ]; then
            log "the router's own station $x ('$sn'): kept, it's the uplink right now"; continue
        fi
        uci delete "wireless.$x"; log "the router's own station $x ('$sn'): gone"
    done
    rm -f "${STATIONS_WAS:?}" "${UPLINKS_WAS:?}"
}

# owrt_wifi_export: every network the box has, "WIFI<tab><enabled 1|0><tab><connected 1|0>
# <tab><ssid>::<password>", from each Travelmate entry (the box's and the router's own) and
# its station's key (none: open), and from each station of the router's own no entry names (a
# network joined through LuCI, the uplink maybe); a box's entry with no station has no password
# to give: "NOTE<tab>..." instead. What wifi_exact would delete that isn't a network here (a
# router's own entry with no station): "GONE<tab><what>". wifi edit reads it (over ssh's stdout, never a command line) to show the
# router's own networks and name everything its sync removes.
owrt_wifi_export() {
    need_trm
    up=$(uplink) now=$(connected)
    theirs=$(trm_theirs)
    { uplinks | while IFS=: read -r u n; do printf 'box %s %s %s\n' "$u" "$(uci -q get "travelmate.$u.device")" "$n"; done
      printf '%s\n' "$theirs" | sed '/^$/d; s/^/router /'; } | while read -r who u d n; do
        [ -n "$u" ] || continue
        x=$(station_on "$d" "$n")
        if [ -z "$x" ] && [ "$who" = router ]; then printf "GONE\tTravelmate's own entry for '%s' (%s, no saved station)\n" "$n" "$d"; continue; fi
        if [ -z "$x" ]; then printf 'NOTE\t%s: no saved station on %s, so no password to bring over\n' "$n" "$d"; continue; fi
        en=1; trm_on "$u" || en=0
        c=0; [ -z "$(on_now "$n")" ] || [ "$(on_now "$n")" != "$up" ] || c=1
        pw=""; [ "$(uci -q get "wireless.$x.encryption" || echo none)" = none ] || pw=$(uci -q get "wireless.$x.key" || true)
        printf 'WIFI\t%s\t%s\t%s::%s\n' "$en" "$c" "$n" "$pw"
    done
    for x in $(owrt_wifi_foreign | cut -d' ' -f1); do
        sn=$(uci -q get "wireless.$x.ssid"); d=$(uci -q get "wireless.$x.device")
        printf '%s\n' "$theirs" | while read -r u td tn; do [ "$td $tn" != "$d $sn" ] || echo y; done | grep -q y && continue
        # A network of the router's own (LuCI's station, say, the uplink maybe): offered like any.
        en=1; [ "$(uci -q get "wireless.$x.disabled")" != 1 ] || en=0
        c=0; [ "$en" = 0 ] || [ -z "$(on_now "$sn")" ] || [ "$(on_now "$sn")" != "$up" ] || c=1
        pw=""; [ "$(uci -q get "wireless.$x.encryption" || echo none)" = none ] || pw=$(uci -q get "wireless.$x.key" || true)
        printf 'WIFI\t%s\t%s\t%s::%s\n' "$en" "$c" "$sn" "$pw"
    done
}

# wifi_entry <n> <ssid> <password or empty> [off]: on each client radio, the router's station for
# it (as it is) or the box's ${W}_sta_<n>_<radio>, and the uplink entry ${W}_up_<n>_<radio>,
# both of the box's made afresh (nothing of what that number held before stays). off: the
# entry is switched off (the router's own entry stays off, as wifi_base left it).
wifi_entry() {
    case "$2" in *"
"*|'') die "a network name can't be empty or hold a line break" ;; esac
    # A radio carrying the box's access points isn't a client too, while another is left.
    aprs=$(ap_radios_now)
    [ -n "$(radios | grep -vxF "$(printf '%s\n' $aprs)" || true)" ] || aprs=""
    for r in $(radios); do
        printf '%s\n' $aprs | grep -qx "$r" && continue
        x=$(station_on "$r" "$2")
        case "$x" in
            ''|${W}_sta_*)
                # One station of the box's per network and radio: another number's goes.
                for dup in $(stations | S="$2" awk -F: -v w="${W}_sta_" 'index($1, w) == 1 && substr($0, length($1) + 2) == ENVIRON["S"] {print $1}'); do
                    [ "$dup" = "${W}_sta_$1_$r" ] || [ "$(uci -q get "wireless.$dup.device")" != "$r" ] || uci delete "wireless.$dup"
                done
                x="${W}_sta_$1_$r"
                uci -q delete "wireless.$x" || true
                uci set "wireless.$x=wifi-iface"
                uci set "wireless.$x.device=$r"
                uci set "wireless.$x.mode=sta"
                uci set "wireless.$x.network=$UPNET"
                uci set "wireless.$x.ssid=$2"
                if [ -n "$3" ]; then uci set "wireless.$x.encryption=sae-mixed"; uci_secret "wireless.$x.key" "$3"
                else uci set "wireless.$x.encryption=none"; fi
                uci set "wireless.$x.disabled=1" ;;        # Travelmate turns on the one it uses
            *) log "Wi-Fi '$2' on $r: the router's own station $x, as it is"
               ! uci -q get "wireless.${W}_sta_$1_$r" >/dev/null || uci delete "wireless.${W}_sta_$1_$r" ;;    # no duplicate
        esac
        u="${W}_up_$1_$r"
        uci -q delete "travelmate.$u" || true
        # The router's own Travelmate entry for this network on this radio is used as it is,
        # switched on (wifi_base had it off): Travelmate pairs a station with the first entry
        # for it, so a second one of the box's beside it would never be used.
        theirs=$(trm_theirs | N="$2" awk -v r="$r" '$2 == r && substr($0, length($1) + length($2) + 3) == ENVIRON["N"] {print $1; exit}')
        if [ -n "$theirs" ]; then
            [ "${4:-}" = off ] || trm_mark "$theirs"
            log "Wi-Fi '$2' on $r: Travelmate's own entry for it, as it is"
            continue
        fi
        uci set "travelmate.$u=uplink"
        uci set "travelmate.$u.device=$r"
        uci set "travelmate.$u.ssid=$2"
        if [ "${4:-}" = off ]; then uci set "travelmate.$u.enabled=0"; else trm_mark "$u"; fi
    done
    uci commit travelmate
}

# wifi_apply: commit, then Wi-Fi and Travelmate restart a second later, detached: the
# ssh session this runs in may be over that Wi-Fi.
wifi_apply() {
    uci commit wireless
    TRM_PAUSED=0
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
    if [ -f "$UPLINKS_WAS" ]; then
        trm_theirs > "$UPLINKS_WAS.now"
        while read -r was d n; do
            u=$(N="$n" awk -v d="$d" '$2 == d && substr($0, length($1) + length($2) + 3) == ENVIRON["N"] {print $1; exit}' "$UPLINKS_WAS.now")
            [ -n "$u" ] || continue
            if [ "$was" = - ]; then uci -q delete "travelmate.$u.enabled" || true; else uci set "travelmate.$u.enabled=$was"; fi
            log "Travelmate's own entry for '$n' ($d) as it was"
        done < "$UPLINKS_WAS"
        rm -f "${UPLINKS_WAS:?}" "$UPLINKS_WAS.now"
    fi
    for u in $(trm_theirs | cut -d' ' -f1); do trm_unmark "$u"; done
    uci set travelmate.global.trm_enabled=0
    uci commit travelmate
    wifi_helper_gone
    uci commit wireless
    TRM_PAUSED=0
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
    first=$(printf '%s\n' "${WIFI_LIST:-}" | grep -v '^[#!]' | grep . | head -n 1)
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
    if [ -n "$pw" ]; then uci set "wireless.$x.encryption=sae-mixed"; uci_secret "wireless.$x.key" "$pw"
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
    trm_pause
    wifi_base
    n=$(uplinks | X="$WIFI_SSID" awk -F: -v own="${W}_up_" 'substr($0, length($1) + 2) == ENVIRON["X"] {$1 = substr($1, length(own) + 1); sub(/_.*/, "", $1); print $1; exit}')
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
    # An empty list (an unedited example, comments only) would take every uplink off: only on
    # purpose, as wifi remove all.
    printf '%s\n' "${WIFI_LIST:-}" | grep -q . \
        || die "the Wi-Fi list is empty: nothing was changed (${CTL} wifi remove all takes every network off)"
    trm_pause
    wifi_base
    for u in $(uplinks | cut -d: -f1); do uci delete "travelmate.$u"; done
    up=$(uplink) now=$(connected) n=1 keep=""
    # A station of the box's for a network no longer listed that's the uplink right now is
    # kept (below), and so is its number: the list's networks are numbered around it, or the
    # first of them would be made over it and the uplink would drop.
    listed=$(printf '%s\n' "$WIFI_LIST" | sed 's/::.*//; s/^!//')
    held=" "
    for st in $(stations | cut -d: -f1); do
        case "$st" in ${W}_sta_*) ;; *) continue ;; esac
        sn=$(uci -q get "wireless.$st.ssid")
        printf '%s\n' "$listed" | grep -qxF -- "$sn" && continue
        [ -n "$(on_now "$sn")" ] && [ "$(on_now "$sn")" = "$up" ] || continue
        num=${st#"${W}_sta_"}; held="$held${num%%_*} "
    done
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        off=""; case "$line" in '!'*) off=off line=${line#!} ;; esac
        # Marked off while it's the uplink right now: left on, or the box would drop off it.
        if [ -n "$off" ] && [ -n "$(on_now "${line%%::*}")" ] && [ "$(on_now "${line%%::*}")" = "$up" ]; then
            off=""; log "Wi-Fi '${line%%::*}': marked off, but it's the ${THING}'s uplink right now: left on (plug in ethernet, or join another, and sync again)"
        fi
        while case "$held" in *" $n "*) true ;; *) false ;; esac; do n=$((n + 1)); done
        wifi_entry "$n" "${line%%::*}" "${line#*::}" $off
        keep="$keep
${line%%::*}"
        if [ -n "$off" ]; then log "Wi-Fi '${line%%::*}': uplink $n, off (saved, never joined)"
        else log "Wi-Fi '${line%%::*}': uplink $n"; fi
        n=$((n + 1))
    done <<EOF
$WIFI_LIST
EOF
    WIFI_LIST=""
    while IFS=: read -r x ssid; do
        case "$x" in ${W}_sta_*) ;; *) continue ;; esac
        printf '%s\n' "$keep" | grep -qxF -- "$ssid" && continue
        d=$(on_now "$ssid")
        if [ -n "$d" ] && [ "$d" = "$up" ]; then
            log "kept Wi-Fi '$ssid', not in the list, because it's the ${THING}'s uplink right now: plug in ethernet and sync again"
            continue
        fi
        uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x, not in the list)"
    done <<EOF
$(stations)
EOF
    ap_clear_uplinks "$(ap_radios_now)"; uci commit travelmate
    wifi_apply
}

owrt_wifi_remove() {
    need_trm; need WIFI_SSID
    trm_pause
    notes; owrt_wifi_adopt
    up=$(uplink) now=$(connected) found=""
    while IFS=: read -r u ssid; do
        [ -n "$u" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$ssid" = "$WIFI_SSID" ] || continue
        d=$(on_now "$ssid")
        if [ -n "$d" ] && [ "$d" = "$up" ]; then
            die "'$ssid' is the ${THING}'s uplink right now: plug in ethernet first, then run this again (nothing was changed)"
        fi
        found="$found $u"
    done <<EOF
$(uplinks)
EOF
    # A listed network can be joined through the router's own Travelmate entry (wifi_entry):
    # removing it switches that entry off.
    mine=$(trm_theirs | N="$WIFI_SSID" awk 'ENVIRON["N"] == "all" || substr($0, length($1) + length($2) + 3) == ENVIRON["N"] {print $1}')
    for t in $mine; do
        trm_on "$t" || continue
        trm_unmark "$t"
        uci set "travelmate.$t.enabled=0"; log "Wi-Fi '$(uci -q get "travelmate.$t.ssid")': Travelmate's own entry off"
        found="$found -"
    done
    [ -n "$found" ] || { log "no Wi-Fi named '$WIFI_SSID' in the box's list (${CTL} wifi lists them)"; return 0; }
    for u in $found; do
        [ "$u" != - ] || continue
        ssid=$(uci -q get "travelmate.$u.ssid"); x="${W}_sta_${u#${W}_up_}"
        uci delete "travelmate.$u"
        if uci -q get "wireless.$x" >/dev/null; then uci delete "wireless.$x"; log "removed Wi-Fi '$ssid' ($x)"
        else log "Wi-Fi '$ssid' off Travelmate's list (the router's own station stays)"; fi
    done
    uci commit travelmate
    if [ -z "$(uplinks)" ]; then wifi_off; return 0; fi
    wifi_apply
}


# --- access points (ap.conf): the Wi-Fi networks the box broadcasts ---
#
# AP_LIST: "name::password" lines (password empty: open), an optional @2g or @5g at the
# end keeping one to that band; an "ap_radios=0,1" line (numbers or radio names) says which
# radios carry them. Without one, the radios the box's Wi-Fi uplink isn't on: an access
# point on the uplink's radio must use the uplink's channel, and on many drivers can't
# start while the uplink has no connection, or drops while Travelmate scans. A box whose
# every radio carries the uplink (one radio) gets them there anyway, said so. Each listed
# network gets an access point on each of those radios (or that band's), on the LAN: the router's own access point for that name on that
# radio, taken in hand (only its on/off changes; how it was is noted in $WDIR/aps-was),
# else the box's wireless.${W}_ap_<n>_<radio>. One network is on at a time: the first
# listed, unless another listed one is on now (LuCI, or ap use), which stays on. The
# router's own access points for names not listed are left as they are.

aps() { uci -q show wireless | sed -n "s/^wireless\.\([^.]*\)\.mode='ap'$/\1/p"; }
ap_ours() { case "$1" in ${W}_ap_*) return 0 ;; esac; return 1; }
ap_on() { [ "$(uci -q get "wireless.$1.disabled")" != 1 ]; }
radio_band() {
    b=$(uci -q get "wireless.$1.band")
    [ -n "$b" ] || case "$(uci -q get "wireless.$1.hwmode")" in 11a) b=5g ;; *) b=2g ;; esac
    echo "$b"
}
# ap_lines: AP_LIST's lines, "<name>US<password>US<band or empty>", US the unit separator
# (\037): not whitespace to read's IFS, so an empty password stays a field (guest::@5g).
US=$(printf '\037')
ap_lines() {
    printf '%s\n' "${AP_LIST:-}" | awk -v us="$US" 'index($0, "::") > 1 {
        n = substr($0, 1, index($0, "::") - 1); p = substr($0, index($0, "::") + 2); b = ""
        if (p ~ /@[256]g$/) { b = substr(p, length(p) - 1); p = substr(p, 1, length(p) - 3) }
        print n us p us b}'
}
# ap_radios: the radios that carry the access points (above), one a line.
ap_radios() {
    apr=$(printf '%s\n' "${AP_LIST:-}" | sed -n 's/^ap_radios=//p' | tail -n 1)
    if [ -n "$apr" ]; then
        printf '%s\n' "$apr" | tr ',' '\n' | sed 's/^\([0-9][0-9]*\)$/radio\1/' | while read -r r; do
            [ -n "$r" ] || continue
            if [ "$(uci -q get "wireless.$r")" = wifi-device ]; then echo "$r"; else log "ap_radios: no radio $r here"; fi
        done
        return 0
    fi
    all=$(radios)
    if [ "$(printf '%s\n' "$all" | grep -c .)" -le 1 ]; then
        [ -z "$(stations)" ] || log "one radio here, the Wi-Fi uplink's too: the access points share it (they follow its channel, and may drop while it reconnects)"
        printf '%s\n' "$all"
        return 0
    fi
    # Two or more: one is the client radio, the rest carry the access points.
    client=$(client_radio)
    log "client radio: $client ($(radio_band "$client")), the Wi-Fi uplink's; the access points on the others"
    printf '%s\n' "$all" | grep -vx "$client"
}

# client_radio: the radio the Wi-Fi uplink is on now; with none connected, the 2.4 GHz
# one (farther reach for a hotel's Wi-Fi), else the first.
client_radio() {
    c=$(connected | head -n 1)
    if [ -n "$c" ]; then
        for x in $(stations | cut -d: -f1); do
            [ "$(uci -q get "wireless.$x.disabled")" != 1 ] || continue
            [ "$(uci -q get "wireless.$x.ssid")" = "${c#*:}" ] && { uci -q get "wireless.$x.device"; return 0; }
        done
    fi
    for r in $(radios); do [ "$(radio_band "$r")" = 2g ] && { echo "$r"; return 0; }; done
    radios | head -n 1
}

# ap_radios_now: the radios carrying the box's access points (its own, and those in hand).
ap_radios_now() { for a in $(ap_managed); do uci -q get "wireless.$a.device"; done | sort -u; }

# ap_clear_uplinks <radios>: the box's own stations and Travelmate entries off those
# radios, while another radio is left for the uplink: one radio a client, the others
# access points (no shared channel, no access point dropping while the uplink scans).
ap_clear_uplinks() {
    [ -n "$1" ] || return 0
    left=$(radios | grep -vxF "$(printf '%s\n' $1)" || true)
    [ -n "$left" ] || return 0
    for r in $1; do
        for u in $(uci -q show travelmate 2>/dev/null | sed -n "s/^travelmate\.\(${W}_up_[0-9]*_$r\)=uplink\$/\1/p"); do
            uci delete "travelmate.$u"; TRM_CHANGED=1
        done
        for x in $(stations | cut -d: -f1 | grep "^${W}_sta_[0-9]*_$r\$" || true); do
            uci delete "wireless.$x"; log "Wi-Fi uplink entry $x off $r: $r carries the access points"
        done
    done
}

# ap_taken: the router's own access points the box has in hand (listed names), from the notes.
ap_taken() { cut -d' ' -f1 "$WDIR/aps-was" 2>/dev/null || true; }
# ap_managed: the access points whose on/off the box decides: its own, and those in hand.
ap_managed() { for a in $(aps); do if ap_ours "$a" || ap_taken | grep -qx "$a"; then echo "$a"; fi; done; }
# ap_on_now <names, one per line>: the first of them with an access point on.
ap_on_now() {
    while IFS= read -r n; do
        for a in $(aps); do
            [ "$(uci -q get "wireless.$a.ssid")" = "$n" ] && ap_on "$a" && { echo "$n"; return 0; }
        done
    done
    return 0
}
# ap_crypto: WPA2/WPA3 where the Wi-Fi daemon has WPA3 (SAE), else WPA2.
ap_crypto() { if hostapd -vsae >/dev/null 2>&1 || wpad -vsae >/dev/null 2>&1; then echo sae-mixed; else echo psk2; fi; }

# ap_put_back <section>: a router's own access point no longer in hand, as it was.
ap_put_back() {
    was=$(awk -v s="$1" '$1 == s {print $2; exit}' "$WDIR/aps-was" 2>/dev/null)
    if uci -q get "wireless.$1" >/dev/null; then
        if [ "$was" = - ]; then uci -q delete "wireless.$1.disabled" || true; else uci set "wireless.$1.disabled=$was"; fi
        log "access point $1 ($(uci -q get "wireless.$1.ssid")) as it was"
    fi
    grep -v "^$1 " "$WDIR/aps-was" > "$WDIR/aps-was.new" || true; mv -f "$WDIR/aps-was.new" "$WDIR/aps-was"
}

# ap_switch <name>: that network's access points on, the others the box decides off.
ap_switch() {
    for a in $(ap_managed); do
        if [ "$(uci -q get "wireless.$a.ssid")" = "$1" ]; then
            uci -q delete "wireless.$a.disabled" || true
            r=$(uci -q get "wireless.$a.device")
            [ "$(uci -q get "wireless.$r.disabled")" != 1 ] || { uci set "wireless.$r.disabled=0"; log "radio $r on (it was off)"; }
        else uci set "wireless.$a.disabled=1"; fi
    done
}

# ap_apply: commit and reload the Wi-Fi if anything changed (<was>: uci show wireless,
# sorted, before), detached: a session over that Wi-Fi may drop for a moment.
ap_apply() {
    if [ "$1" = "$(uci -q show wireless | sort)" ] && [ "${TRM_CHANGED:-0}" = 0 ]; then
        uci revert wireless; log "access points as they were"; return 0
    fi
    uci commit wireless
    if [ "${TRM_CHANGED:-0}" = 1 ] || [ "$TRM_PAUSED" = 1 ]; then
        TRM_PAUSED=0
        uci commit travelmate
        ( sleep 1; wifi reload; /etc/init.d/travelmate restart ) </dev/null >/dev/null 2>&1 &
    else ( sleep 1; wifi reload ) </dev/null >/dev/null 2>&1 &
    fi
    log "Wi-Fi restarts in a second (a session over Wi-Fi may drop for a moment)"
}

owrt_ap_sync() {
    trm_pause
    mkdir -p "$WDIR"; touch "$WDIR/aps-was"
    was=$(uci -q show wireless | sort)
    names=$(ap_lines | cut -d "$US" -f1)
    on=$(printf '%s\n' "$names" | ap_on_now)
    [ -n "$on" ] || on=$(printf '%s\n' "$names" | head -n 1)
    for a in $(aps); do ap_ours "$a" && uci delete "wireless.$a"; done
    # In hand no longer (its name gone from the list): as it was.
    for a in $(ap_taken); do
        printf '%s\n' "$names" | grep -qxF -- "$(uci -q get "wireless.$a.ssid")" || ap_put_back "$a"
    done
    crypto=$(ap_crypto) i=0
    use="  "
    if [ -n "$names" ]; then
        use=" $(ap_radios | tr '\n' ' ') "
        [ "$use" != "  " ] || die "no radio to put the access points on (ap_radios)"
        log "access points on:$(printf '%s' "$use" | sed 's/ *$//')"
    fi
    # Straight from ap_lines: the passwords are never in a file of their own.
    ap_lines | awk '{print NR "\037" $0}' | while IFS="$US" read -r i n p b; do
        found=""
        for r in $(radios); do
            case "$use" in *" $r "*) ;; *) continue ;; esac
            [ -z "$b" ] || [ "$(radio_band "$r")" = "$b" ] || continue
            found=1
            own=""
            for a in $(aps); do
                ! ap_ours "$a" && [ "$(uci -q get "wireless.$a.device")" = "$r" ] && [ "$(uci -q get "wireless.$a.ssid")" = "$n" ] && { own=$a; break; }
            done
            if [ -n "$own" ]; then
                ap_taken | grep -qx "$own" || echo "$own $(uci -q get "wireless.$own.disabled" || echo -)" >> "$WDIR/aps-was"
                log "access point '$n' on $r ($(radio_band "$r")): the router's own $own"
                continue
            fi
            x="${W}_ap_${i}_$r"
            uci set "wireless.$x=wifi-iface"
            uci set "wireless.$x.device=$r"
            uci set "wireless.$x.mode=ap"
            uci set "wireless.$x.network=lan"
            uci set "wireless.$x.ssid=$n"
            if [ -n "$p" ]; then uci set "wireless.$x.encryption=$crypto"; uci_secret "wireless.$x.key" "$p"
            else uci set "wireless.$x.encryption=none"; fi
            uci set "wireless.$x.disabled=1"
            log "access point '$n' on $r ($(radio_band "$r"))"
        done
        [ -n "$found" ] || log "access point '$n': no ${b} radio here"
    done
    [ -s "$WDIR/aps-was" ] || rm -f "$WDIR/aps-was"
    TRM_CHANGED=0
    ap_clear_uplinks "$(ap_radios_now)"
    if [ -n "$on" ]; then ap_switch "$on"; log "on: '$on'"
    else log "no access points listed: the box broadcasts only the router's own"; fi
    ap_apply "$was"
}

owrt_ap_use() {
    need AP_SSID
    managed=$(ap_managed)
    printf '%s\n' "$managed" | while read -r a; do [ -n "$a" ] && uci -q get "wireless.$a.ssid"; done | grep -qxF -- "$AP_SSID" \
        || die "no access point '$AP_SSID' in the box's list (${CTL} ap sync makes them from ap.conf)"
    trm_pause
    was=$(uci -q show wireless | sort)
    ap_switch "$AP_SSID"
    log "on: '$AP_SSID'"
    ap_apply "$was"
}

owrt_ap_list() {
    managed=" $(ap_managed | tr '\n' ' ') "
    for r in $(radios); do
        st=on; [ "$(uci -q get "wireless.$r.disabled")" != 1 ] || st=off
        echo "radio $r: $(radio_band "$r"), channel $(uci -q get "wireless.$r.channel" || echo auto), $st"
    done
    [ -n "$(aps)" ] || { echo "access points: none"; return 0; }
    echo "access points:"
    for a in $(aps); do
        s=on; ap_on "$a" || s=off
        case "$managed" in *" $a "*) who="" ;; *) who="  (the router's own, not in the list: left as it is)" ;; esac
        echo "  $(uci -q get "wireless.$a.ssid")  $(uci -q get "wireless.$a.device") ($(radio_band "$(uci -q get "wireless.$a.device")")), $s$who"
    done
}

# --- the ethernet port: the box's LAN, or its uplink ---
#
# The box's, not a tool's (as its Wi-Fi is): owrt-port (this folder's, installed by either
# tool at PORT_HELPER) does it, so both tools' port, LuCI's two pages and System > Startup
# (owrt-port: Start = the uplink, Stop = the LAN) run the same code. One port: the LAN, or
# out of the LAN bridge as the uplink owrt_wan. Two: the wan port the uplink (as shipped),
# or a second LAN port. Its notes: $WDIR/port-lan, $WDIR/wan-port.
PORT_HELPER=/usr/local/sbin/owrt-port
UPLINKS_HOOK=/etc/hotplug.d/iface/92-owrt-uplinks   # an uplink or a tunnel up: tunnels onto the best uplink (owrt-port endpoints)
KEEP_DIR=/lib/upgrade/keep.d

# owrt_keep <name> <path>...: what the box's backups (sysupgrade -b, LuCI's Backup) and a
# reflash that keeps settings carry: OpenWrt's keep.d list, as packages have, written
# whole each time. Paths may be directories or globs (sysupgrade expands them); the list
# names itself, so a box restored from a backup keeps it too. /etc/config is kept anyway.
owrt_keep() {
    n=$1; shift
    mkdir -p "$KEEP_DIR"
    { echo "# $n: its files, kept in the box's backups and through a sysupgrade (written by its tool)"
      echo "$KEEP_DIR/$n"
      for p in "$@"; do echo "$p"; done; } > "$KEEP_DIR/$n"
}

# owrt_port [wan|lan | priority [high|low]]: none: PORT=wan|lan|wanport|wanlan (and WANPORT=,
# PRIORITY=); else move it, or set its priority against Wi-Fi (owrt-port says each).
owrt_port() {
    [ -x "$PORT_HELPER" ] || die "$PORT_HELPER is missing (tpk-ctl link or wrt-ctl sync installs it)"
    "$PORT_HELPER" "$@"
}

# owrt_port_service: System > Startup's switch for the port, and the hook that keeps the
# tunnels on the best uplink (with the helper, by either tool).
owrt_port_service() {
    put 755 /etc/init.d/owrt-port <<'EOF'
#!/bin/sh /etc/rc.common
# owrt-port: the box's ethernet port. LuCI's System > Startup: Start makes it the uplink, Stop
# puts it back in the LAN. It stays as it was set across reboots, so boot does nothing.
START=19
boot() { :; }
start() { /usr/local/sbin/owrt-port wan; }
stop() { /usr/local/sbin/owrt-port lan; }
shutdown() { :; }    # not at power-off: the port keeps its role
EOF
    put 755 "$UPLINKS_HOOK" <<'EOF'
#!/bin/sh
# owrt: an uplink up: a tunnel left on another one (it came up while this one was down) is
# brought up again through the best one (owrt-port endpoints). A tunnel up: the same, for
# that one (it can come up onto a worse uplink's old route after the uplink's own check).
# Detached: it waits for the tunnel to go down. (openwrt-lib.sh's owrt_port_service)
[ "$ACTION" = ifup ] || exit 0
case "$INTERFACE" in loopback|lan|pucknet) exit 0 ;; esac
[ -x /usr/local/sbin/owrt-port ] || exit 0
only=""; [ "$(uci -q get "network.$INTERFACE.proto")" != wireguard ] || only=$INTERFACE
( /usr/local/sbin/owrt-port endpoints $only ) </dev/null >/dev/null 2>&1 &
EOF
    owrt_keep owrt "$PORT_HELPER" /etc/init.d/owrt-port '/etc/rc.d/*owrt-port' "$UPLINKS_HOOK" "$WDIR/"   # $WDIR: the port's and Wi-Fi's notes
}

# owrt_port_info: what check says about the port, one line (reads only).
owrt_port_info() {
    wp=$(uci -q get network.wan.device || true)
    if [ -f "$WDIR/port-lan" ]; then echo "the ethernet port is the uplink (port lan puts it back in the LAN)"
    elif [ -n "$wp" ] && [ "$(uci -q get network.wan.disabled)" = 1 ] \
        && uci -q show network | grep -E "^network\.[^.]*\.ports=" | grep -q "'$wp'"; then
        echo "two ethernet ports, both LAN: the wan port ($wp) is a LAN port (port wan makes it the uplink again)"
    elif [ -n "$wp" ] && [ -e "/sys/class/net/$wp" ]; then
        echo "two ethernet ports: the wan port ($wp) is the uplink when plugged in, the other the LAN (port lan makes it a second LAN port)"
    else echo "the ethernet port is in the LAN (port wan makes it the uplink)"; fi
}

# owrt_port_undo <the other tool's helper>: a tool going. The port stays as it is (the box's;
# port lan puts it back); its helper and switch go only with the port as shipped and the
# other tool not on the box.
owrt_port_undo() {
    if [ -f "$WDIR/port-lan" ] || [ -f "$WDIR/wan-port" ]; then
        log "kept: the ethernet port as it's set, and $PORT_HELPER (port lan, or its Stop in System > Startup, puts it back)"
        return 0
    fi
    [ ! -x "$1" ] || return 0
    [ ! -x /etc/init.d/owrt-port ] || { /etc/init.d/owrt-port disable; rm -f /etc/init.d/owrt-port; }
    rm -f "${PORT_HELPER:?}" "${UPLINKS_HOOK:?}" "${KEEP_DIR:?}/owrt"
}

# --- the web page: HTTPS (LuCI's web server, uhttpd) ---
#
# One of the settings of the router's own that both tools change only when asked
# (https on|off; lan is the other; init also sets the hostname, each time): uhttpd.main, a named section (so uci never renames it). On: HTTPS on
# 443, and plain HTTP sent there. Off: plain HTTP only, nothing on 443. A small router
# does TLS in software (0.3-1 s a connection on a 580 MHz MIPS), so off is much quicker.

: "${USTREAM_SSL:=/lib/libustream-ssl.so}"     # uhttpd's TLS, when a TLS library is installed

https_need() { uci -q get uhttpd.main >/dev/null || die "no web server here (uhttpd.main): LuCI isn't installed"; }
https_url() {
    a=$(uci -q get network.lan.ipaddr | cut -d/ -f1)
    echo "$1://${a:-<the LAN address>}/"
}

# owrt_https_state: the web page's HTTPS, one word: on (HTTP sent to HTTPS), off (plain HTTP
# only), both (HTTPS too, HTTP not sent there: OpenWrt's default), none (no uhttpd). Its one
# home: https shows it, and the wrt helper's status reports it (put in there, as
# owrt_takes_default is).
owrt_https_state() {
    uci -q get uhttpd.main >/dev/null || { echo none; return 0; }
    [ -n "$(uci -q get uhttpd.main.listen_https)" ] || { echo off; return 0; }
    case "$(uci -q get uhttpd.main.redirect_https)" in 1|on|true|yes|enabled) echo on ;; *) echo both ;; esac
}

# owrt_wifi_state: the Wi-Fi uplink as Travelmate reports it, two lines for the status
# pages: TRM_SSID=<the network it's on> (empty when on none) and TRM_STATE=<its status as it
# says it, e.g. "connected, net ok/58"; "net cp" is a captive portal> (empty: no Travelmate,
# or it hasn't run). From its runtime file: trm_rtfile, else 2.4's in /var/run/travelmate,
# else 2.x's /tmp/trm_runtime.json. Its one home: the wrt helper's status and
# tunnel-puck-status (LuCI's pages) have it put in at their @wifi_state@ line.
owrt_wifi_state() {
    trf=$(uci -q get travelmate.global.trm_rtfile || true)
    for trf in $trf /var/run/travelmate/travelmate.runtime.json /tmp/trm_runtime.json; do [ -s "$trf" ] && break; done
    trs=$(jsonfilter -i "$trf" -e '@.data.travelmate_status' 2>/dev/null || true)
    tri=$(jsonfilter -i "$trf" -e '@.data.station_id' 2>/dev/null || true)
    # station_id is <radio>/<network>/<bssid or ->: a network's name may hold a /.
    case "$trs" in connected*) tri=${tri#*/}; tri=${tri%/*} ;; *) tri="" ;; esac
    echo "TRM_SSID=$tri"
    echo "TRM_STATE=$trs"
}

# https_restart: uhttpd anew. A session in the page drops, and comes back at the new address.
https_restart() { uci commit uhttpd; /etc/init.d/uhttpd restart >/dev/null 2>&1 || die "uhttpd didn't restart"; }

owrt_https_show() {
    https_need
    case "$(owrt_https_state)" in
        off) echo "https: off (plain HTTP only: $(https_url http))" ;;
        on) echo "https: on ($(https_url https); plain HTTP is sent there)" ;;
        *) echo "https: on, not forced (both $(https_url http) and $(https_url https): ${CTL} <name> https on|off picks one)" ;;
    esac
}

owrt_https_on() {
    https_need
    [ -e "$USTREAM_SSL" ] || die "uhttpd has no TLS library here: install luci-ssl first (apk add luci-ssl, or opkg install luci-ssl)"
    # The certificate: the router's own, or uhttpd's init makes one (px5g or openssl) when it's missing.
    cert=$(uci -q get uhttpd.main.cert || echo /etc/uhttpd.crt)
    [ -s "$cert" ] || command -v px5g >/dev/null || command -v openssl >/dev/null \
        || die "no certificate ($cert) and nothing to make one: install luci-ssl first"
    uci -q get uhttpd.main.cert >/dev/null || uci set uhttpd.main.cert=/etc/uhttpd.crt
    uci -q get uhttpd.main.key >/dev/null || uci set uhttpd.main.key=/etc/uhttpd.key
    uci -q delete uhttpd.main.listen_https || true      # gone already: off before
    uci add_list uhttpd.main.listen_https='0.0.0.0:443'
    uci add_list uhttpd.main.listen_https='[::]:443'
    uci set uhttpd.main.redirect_https=1
    https_restart
    log "HTTPS on: $(https_url https) (plain HTTP is sent there; the browser warns once about the router's own certificate)"
}

owrt_https_off() {
    https_need
    uci -q delete uhttpd.main.listen_https || true      # gone already: off again
    uci set uhttpd.main.redirect_https=0
    https_restart
    log "HTTPS off: $(https_url http) (a browser that remembers https:// gets no answer there: type http://)"
}

# --- the box's own settings: init and settings set them (owrt_settings) ---
#
# What a small box runs besides the tunnels, as the tool's settings file says (wrt-ctl:
# router.conf), each sent only when set (BOX_*; empty: left as it is):
#   BOX_HTTPS        on|off: the web page (owrt_https_on/off; only when it differs)
#   BOX_PROACTIVE    on|off: Travelmate's proactive scanning (on: it keeps looking for a
#                    better network while connected, restarting the radio to look)
#   BOX_WG_WATCHDOG  <minutes>|off: how often cron runs OpenWrt's wireguard_watchdog
#                    (re-resolves idle peers' endpoints); the one cron line for it
#   BOX_LOG_KB       <KB>|off: the log kept on flash across reboots (OWRT_LOG), at most
#                    that much (logd's file, then its older half in .old), and never more
#                    than a quarter of the flash that's free; off: memory only again
OWRT_LOG=/etc/owrt/log/messages
WG_WATCHDOG=/usr/bin/wireguard_watchdog

owrt_settings() {
    settings_https
    settings_proactive
    settings_watchdog
    settings_log
}

settings_https() {
    [ -n "${BOX_HTTPS:-}" ] || return 0
    if ! uci -q get uhttpd.main >/dev/null; then log "https: no web server here (LuCI isn't installed)"; return 0; fi
    if [ "$(owrt_https_state)" = "$BOX_HTTPS" ]; then log "https: $BOX_HTTPS"; return 0; fi
    "owrt_https_$BOX_HTTPS"
}

settings_proactive() {
    [ -n "${BOX_PROACTIVE:-}" ] || return 0
    uci -q get travelmate.global >/dev/null || return 0
    want=0; [ "$BOX_PROACTIVE" = off ] || want=1
    if [ "$(uci -q get travelmate.global.trm_proactive || true)" = "$want" ]; then
        log "Travelmate's proactive scanning: $BOX_PROACTIVE"; return 0
    fi
    uci set "travelmate.global.trm_proactive=$want"
    uci commit travelmate
    if /etc/init.d/travelmate enabled; then
        ( sleep 1; /etc/init.d/travelmate restart ) </dev/null >/dev/null 2>&1 &
    fi
    if [ "$want" = 0 ]; then log "Travelmate's proactive scanning off: it stays on the network it has until that drops"
    else log "Travelmate's proactive scanning on: it keeps looking for a better listed network while connected"; fi
}

settings_watchdog() {
    [ -n "${BOX_WG_WATCHDOG:-}" ] || return 0
    tab=/etc/crontabs/root
    case "$BOX_WG_WATCHDOG" in
        off) line="" ;;
        1) line="* * * * * $WG_WATCHDOG" ;;
        60) line="0 * * * * $WG_WATCHDOG" ;;
        *) line="*/$BOX_WG_WATCHDOG * * * * $WG_WATCHDOG" ;;
    esac
    if [ -n "$line" ] && [ ! -x "$WG_WATCHDOG" ]; then
        log "WireGuard watchdog: $WG_WATCHDOG isn't here (wireguard-tools brings it): no cron line"; line=""
    fi
    # Its lines are any naming it (one written by hand, with its path or without).
    now=$(grep -F wireguard_watchdog "$tab" 2>/dev/null || true)
    if [ "$now" = "$line" ]; then
        log "WireGuard watchdog: ${line:+every $BOX_WG_WATCHDOG min}${line:-off}"; return 0
    fi
    cron_line wireguard_watchdog "$line"
    if [ -n "$line" ]; then log "WireGuard watchdog: every $BOX_WG_WATCHDOG min (cron)"
    else log "WireGuard watchdog: off (its cron line is gone)"; fi
}

# log_kb <file>...: their size together, in KB (rounded up; 0 for none).
log_kb() { for f in "$@"; do [ -f "$f" ] && wc -c < "$f"; done | awk '{n += $1} END {print int((n + 1023) / 1024)}'; }

settings_log() {
    [ -n "${BOX_LOG_KB:-}" ] || return 0
    s='system.@system[0]'
    file=$(uci -q get "$s.log_file" || true)
    if [ "$BOX_LOG_KB" = off ]; then
        [ "$file" = "$OWRT_LOG" ] || { log "log: in memory only"; return 0; }
        buf=$(uci -q get "$s.log_buffer_size" || echo 64)
        uci -q delete "$s.log_file" || true
        uci set "$s.log_size=$buf"
        uci -q delete "$s.log_buffer_size" || true
        uci -q delete "$s.cronloglevel" || true
        uci commit system
        /etc/init.d/log restart >/dev/null 2>&1 || true
        /etc/init.d/cron restart >/dev/null 2>&1 || true
        rm -f "$OWRT_LOG" "$OWRT_LOG.old"
        log "log: in memory only again (the kept one on flash is deleted)"
        return 0
    fi
    if [ -n "$file" ] && [ "$file" != "$OWRT_LOG" ]; then
        log "log: the router keeps its own log file ($file): left as it is"; return 0
    fi
    # The cap: a quarter of the flash that's free, counting what the kept log has now.
    free=$(df -k /overlay 2>/dev/null | awk 'NR == 2 {print $4}')
    [ -n "$free" ] || free=$(df -k / | awk 'NR == 2 {print $4}')
    cap=$(( (free + $(log_kb "$OWRT_LOG" "$OWRT_LOG.old")) / 4 ))
    kb=$BOX_LOG_KB
    if [ "$kb" -gt "$cap" ]; then
        kb=$cap; log "log: $BOX_LOG_KB KB asked for, $kb kept: a quarter of the free flash (${free} KB)"
    fi
    half=$((kb / 2))
    if [ "$half" -lt 8 ]; then
        log "WARN log: too little free flash (${free} KB) to keep one: it stays as it was ($( [ "$file" = "$OWRT_LOG" ] && echo "on flash, $(uci -q get "$s.log_size") KB a half" || echo "memory only"))"
        return 0
    fi
    if [ "$file" = "$OWRT_LOG" ] && [ "$(uci -q get "$s.log_size")" = "$half" ] \
            && [ "$(uci -q get "$s.cronloglevel" || true)" = 9 ]; then
        log "log: kept on flash ($OWRT_LOG, $kb KB at most)"; return 0
    fi
    # The memory buffer stays its size (log_size was both until log_buffer_size says it).
    buf=$(uci -q get "$s.log_buffer_size" || true)
    [ -n "$buf" ] || [ "$file" = "$OWRT_LOG" ] || buf=$(uci -q get "$s.log_size" || true)
    [ -n "$buf" ] || buf=64
    mkdir -p "${OWRT_LOG%/*}"
    # logd starts over when it restarts: what it has now goes first in the file it then writes.
    [ -s "$OWRT_LOG" ] || logread > "$OWRT_LOG" 2>/dev/null || true
    uci set "$s.log_file=$OWRT_LOG"
    uci set "$s.log_size=$half"
    uci set "$s.log_buffer_size=$buf"
    uci set "$s.cronloglevel=9"          # not cron's line for every job it starts (one a minute)
    uci commit system
    /etc/init.d/log restart >/dev/null 2>&1 || true
    /etc/init.d/cron restart >/dev/null 2>&1 || true
    log "log: kept on flash in $OWRT_LOG, $kb KB at most ($half KB, then that half moves to .old); cron's per-job lines left out"
}

# --- the box's LAN address (network lan) ---
#
# The other setting of the router's own that both tools change only when asked (lan
# <address/bits>), as https is. tpk-ctl and wrt-ctl check the address against the tools'
# ranges (NETWORKS.md); here, against the uplink's network, which only the box knows. The
# DHCP pool (dhcp.lan's start and limit) is relative to the network, so it follows.

# bits_of <netmask>: 255.255.255.0 -> 24.
bits_of() {
    printf '%s\n' "$1" | awk -F. '{n = 0; for (i = 1; i <= 4; i++) {v = $i; while (v > 0) {n += v % 2; v = int(v / 2)}} print n}'
}

# net_range <address/bits>: "<first> <last>" of its network, as numbers.
net_range() {
    printf '%s\n' "$1" | awk -F '[./]' '{a = (($1 * 256 + $2) * 256 + $3) * 256 + $4; s = 2 ^ (32 - $5)
        n = a - a % s; printf "%.0f %.0f\n", n, n + s - 1}'
}

# nets_overlap <address/bits> <address/bits>: true when their networks share an address.
nets_overlap() {
    # shellcheck disable=SC2046    # two numbers each, split on purpose
    set -- $(net_range "$1") $(net_range "$2")
    awk -v a="$1" -v b="$2" -v c="$3" -v d="$4" 'BEGIN {exit !(a <= d && c <= b)}'
}

# owrt_hostname <name>: the box's hostname (LuCI's header and tab, its name on the LAN) as
# the tools store it (fleet/appliances/<name>), set at each init. Only a-z, 0-9 and -.
owrt_hostname() {
    case "$1" in ''|*[!a-z0-9-]*) die "a box name for the hostname: a-z, 0-9 and - only (got '$1')" ;; esac
    [ "$(uci -q get system.@system[0].hostname || true)" != "$1" ] || return 0
    uci set "system.@system[0].hostname=$1"
    uci commit system
    /etc/init.d/system reload
    log "hostname: $1"
}

# owrt_lan [<address/bits>]: none: LAN=<the lan network's address/bits>. Else set it:
# LAN=<new> and WAS=<old>; netifd applies it two seconds after this returns, so a session
# over the LAN ends then, and the LAN's devices need a new DHCP lease. Undo leaves it.
# shellcheck disable=SC2120    # the tools' steps pass it; pn_map, here, doesn't
owrt_lan() {
    now=$(uci -q get network.lan.ipaddr || true)
    case "$now" in
        */*|'') ;;
        *) m=$(uci -q get network.lan.netmask || true); now="$now/$(bits_of "${m:-255.255.255.0}")" ;;
    esac
    if [ -z "${1:-}" ]; then echo "LAN=$now"; return 0; fi
    [ -n "$now" ] || die "this box has no network lan with an address (uci network.lan.ipaddr)"
    if [ "$1" = "$now" ]; then echo "LAN=$1"; echo "WAS=$now"; log "the LAN is $1 already"; return 0; fi
    up=$(ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')
    upnet=""
    [ -z "$up" ] || upnet=$(ip -4 -o addr show dev "$up" | awk '{print $4; exit}')
    if [ -n "$upnet" ] && nets_overlap "$1" "$upnet"; then
        die "$1 overlaps the uplink's network ($upnet on $up): pick another"
    fi
    uci set "network.lan.ipaddr=$1"
    uci -q delete network.lan.netmask || true
    uci commit network
    pn_map "$1"                      # pucknet's map of the LAN follows it (when the box has one)
    # Detached, after this session has said its piece: the reload moves the address under it.
    ( sleep 2; /etc/init.d/network reload ) </dev/null >/dev/null 2>&1 &
    echo "LAN=$1"
    echo "WAS=$now"
    log "the LAN moves from $now to $1 in two seconds"
}

# --- pucknet: the dormant link between the boxes (NETWORKS.md) ---
#
# The box's, not a tool's (as its port is): wrt-ctl sync and tpk-ctl pucknet set it up the
# same way from what the Mac sends on stdin (PUCKNET_KEY and PUCKNET_PSK, each alone in its
# file under PN_DIR; PUCKNET_PEERS, the peers file; PUCKNET_PORT), after placing the
# helper (appliances/pucknet/pucknet) at PN_HELPER, so a box that's both a puck and a
# router has one. The interface pucknet (10.102.0.<slot>/32, a peer per slot, a route that
# makes the rest of 10.102.0.0/16 unreachable), its zone pn_zone (input accepted: SSH and
# LuCI on its address; the LAN's traffic masqueraded into it), the port on the uplink
# and on the LAN (open with join or host on, dropped with it off), the LAN's /24 mapped at
# 10.102.<slot>.0/24 (fw4's includes: dnat to the LAN, and nothing else forwarded in from
# pucknet), the hotplug that joins through an uplink and lets go when it's down, and the
# minute check (pucknet watch, kept running by procd: /etc/init.d/pucknet).
# wrt's own two rules (ahead of its kill switch and policy routing) are rules.py's.
PN_DIR=/etc/pucknet
PN_HELPER=/usr/local/sbin/pucknet
PN_HOOK=/etc/hotplug.d/iface/95-pucknet
PN_NFT=/usr/share/nftables.d/chain-pre
PN_SERVICE=/etc/init.d/pucknet     # procd's: the helper's watch, the minute check

# pn_field <n>: the peers file's slot line, field n (2 the slot, 3 map|nomap, 4 join|nojoin,
# 5 host|nohost).
pn_field() { awk -v i="$1" '$1 == "slot" {print $i}' "$PN_DIR/peers" 2>/dev/null; }

# pn_map [<address/bits>]: the LAN's /24 holding the box's address (else the lan network's
# now) at 10.102.<slot>.0/24, for a box that has pucknet and a map; none: nothing.
pn_map() {
    [ -f "$PN_DIR/peers" ] && [ "$(pn_field 3)" = map ] || return 0
    # shellcheck disable=SC2119
    pm=${1:-$(owrt_lan | sed -n 's/^LAN=//p')}
    p24=$(printf '%s\n' "$pm" | sed -n 's|^\([0-9]*\.[0-9]*\.[0-9]*\)\.[0-9]*/.*|\1.0/24|p')
    [ -n "$p24" ] || { log "pucknet: no LAN address to map"; return 0; }
    printf 'iifname "pucknet" ip daddr 10.102.%s.0/24 dnat ip prefix to %s\n' "$(pn_field 2)" "$p24" \
        | put 644 "$PN_NFT/dstnat/30-pucknet.nft"
}

owrt_pucknet() {
    need PUCKNET_KEY PUCKNET_PSK PUCKNET_PEERS PUCKNET_PORT
    [ -x "$PN_HELPER" ] || die "$PN_HELPER is missing (the tool places it first)"
    # Right after init, the restart that gives netifd WireGuard is still under way (about 30s).
    n=0
    while ! has_proto wireguard && pkg_has kmod-wireguard && [ "$n" -lt 45 ]; do
        [ "$n" != 0 ] || log "waiting for the network to restart with WireGuard"
        sleep 2; n=$((n + 1))
    done
    has_proto wireguard || die "no WireGuard here (init installs it)"
    mkdir -p "$PN_DIR"; chmod 700 "$PN_DIR"
    printf '%s\n' "$PUCKNET_KEY" | put 600 "$PN_DIR/key"
    printf '%s\n' "$PUCKNET_PSK" | put 600 "$PN_DIR/psk"
    printf '%s' "$PUCKNET_PEERS" | put 600 "$PN_DIR/peers"
    ps=$(pn_field 2)
    case "$ps" in ''|*[!0-9]*) die "pucknet: the peers file has no slot line" ;; esac
    # The interface, set in place: a run that changes nothing leaves the same config, so
    # netifd doesn't restart it (and drop a box joined now). Its peers and route made afresh,
    # in the same order each time. One uci batch (keys on its stdin, never a command line).
    {
        echo "set network.pucknet=interface"
        echo "set network.pucknet.proto=wireguard"
        echo "set network.pucknet.private_key='$PUCKNET_KEY'"
        echo "set network.pucknet.listen_port='$PUCKNET_PORT'"
        echo "set network.pucknet.addresses=x"
        echo "delete network.pucknet.addresses"
        echo "add_list network.pucknet.addresses='10.102.0.$ps/32'"
        for pp in $(uci -q show network | sed -n 's/^network\.\([^.=]*\)=wireguard_pucknet$/\1/p') pucknet_none; do
            echo "set network.$pp=x"; echo "delete network.$pp"
        done
        awk -v psk="$PUCKNET_PSK" '$1 == "peer" {
            s = "network.pucknet_" $2
            print "set " s "=wireguard_pucknet"
            print "set " s ".description=\047pucknet: slot " $2 "\047"
            print "set " s ".public_key=\047" $3 "\047"
            print "set " s ".preshared_key=\047" psk "\047"
            print "set " s ".route_allowed_ips=1"
            n = split($4, ips, ","); for (i = 1; i <= n; i++) print "add_list " s ".allowed_ips=\047" ips[i] "\047"
        }' "$PN_DIR/peers"
        echo "set network.pucknet_none=route"
        echo "set network.pucknet_none.interface=pucknet"
        echo "set network.pucknet_none.type=unreachable"
        echo "set network.pucknet_none.target=10.102.0.0/16"
    } | uci batch >/dev/null
    uci commit network
    # Its zone, the LAN into it, and the port where the switches have it.
    fw_zone pn_zone pucknet ACCEPT
    uci -q get firewall.pn_zone.network | tr ' ' '\n' | grep -qx pucknet || { uci add_list firewall.pn_zone.network=pucknet; FW_CHANGED=1; }
    [ "$(uci -q get firewall.pn_zone.masq)" = 1 ] || { uci set firewall.pn_zone.masq=1; FW_CHANGED=1; }
    fw_forward pn_fwd_lan lan pucknet
    # Off is a DROP, not no rule: a stock LAN zone accepts all input, so without one a box
    # cabled into it could still join with host off.
    for pw in wan:4:join lan:5:host; do
        pz=${pw%%:*} pf=$(printf '%s' "$pw" | cut -d: -f2) pon=${pw##*:}
        if [ "$(pn_field "$pf")" = "$pon" ]; then pt=ACCEPT pn="boxes join here"; else pt=DROP pn="no box joins here"; fi
        [ "$(uci -q get "firewall.pn_port_$pz.dest_port")" = "$PUCKNET_PORT" ] \
            && [ "$(uci -q get "firewall.pn_port_$pz.target")" = "$pt" ] && continue
        uci set "firewall.pn_port_$pz=rule"
        uci set "firewall.pn_port_$pz.name=pucknet: $pn ($pz)"
        uci set "firewall.pn_port_$pz.src=$pz"
        uci set "firewall.pn_port_$pz.proto=udp"
        uci set "firewall.pn_port_$pz.dest_port=$PUCKNET_PORT"
        uci set "firewall.pn_port_$pz.target=$pt"
        FW_CHANGED=1
    done
    # The LAN mapped, and nothing else forwarded in from pucknet (fw4 reads both at reload).
    if [ "$(pn_field 3)" = map ]; then pn_map; else rm -f "$PN_NFT/dstnat/30-pucknet.nft"; fi
    printf '%s\n' 'iifname "pucknet" ct status dnat accept' 'iifname "pucknet" ct state new drop' \
        | put 644 "$PN_NFT/forward/30-pucknet.nft"
    FW_CHANGED=1
    # SSH on its address too, when dropbear is bound to one interface (by default it isn't).
    di=$(uci -q get 'dropbear.@dropbear[0].Interface' || true)
    if [ -n "$di" ] && [ "$di" != pucknet ] && ! uci -q get dropbear.pn >/dev/null; then
        uci set dropbear.pn=dropbear
        uci set dropbear.pn.Interface=pucknet
        uci set "dropbear.pn.Port=$(uci -q get 'dropbear.@dropbear[0].Port' || echo 22)"
        uci commit dropbear
        /etc/init.d/dropbear restart >/dev/null 2>&1 || true
    fi
    put 755 "$PN_HOOK" <<'PNHOOK'
#!/bin/sh
# pucknet: an uplink (a network in the wan zone) up: join through it; down: let go of the
# boxes joined through it; pucknet itself up (a restart, a boot): join again through every
# uplink. Detached: the join waits for answers. (openwrt-lib.sh's owrt_pucknet)
case "$ACTION" in ifup|ifdown) ;; *) exit 0 ;; esac
if [ "$INTERFACE" = pucknet ]; then
    [ "$ACTION" = ifup ] || exit 0
    ( /usr/local/sbin/pucknet rejoin ) </dev/null >/dev/null 2>&1 &
    exit 0
fi
wz=""
for z in $(uci -q show firewall | sed -n "s/^firewall\.\([^.=]*\)=zone$/\1/p"); do
    [ "$(uci -q get "firewall.$z.name")" = wan ] && { wz=$z; break; }
done
[ -n "$wz" ] && uci -q get "firewall.$wz.network" | tr ' ' '\n' | grep -qx "$INTERFACE" || exit 0
if [ "$ACTION" = ifdown ]; then
    # shellcheck disable=SC2086    # its device too: rejoin records that (none: drops out)
    ( /usr/local/sbin/pucknet down "$INTERFACE" ${DEVICE:-} ) </dev/null >/dev/null 2>&1 &
    exit 0
fi
st=$(ifstatus "$INTERFACE" 2>/dev/null)
gw=$(printf '%s' "$st" | jsonfilter -e '@.route[@.target="0.0.0.0"].nexthop' 2>/dev/null | head -n 1)
ds=$(printf '%s' "$st" | jsonfilter -e '@.data.dhcpserver' 2>/dev/null)
[ "$ds" != "$gw" ] || ds=""
[ -n "$gw$ds" ] || exit 0
# shellcheck disable=SC2086    # an empty one drops out
( /usr/local/sbin/pucknet join "$INTERFACE" $gw $ds ) </dev/null >/dev/null 2>&1 &
PNHOOK
    put 755 "$PN_SERVICE" <<'PNSERVICE'
#!/bin/sh /etc/rc.common
# pucknet: the minute check (pucknet watch), kept running by procd: a box not heard from in
# three minutes is let go. Quiet: nothing in the log each minute, as a cron job would be.
START=99
USE_PROCD=1
start_service() {
    procd_open_instance
    procd_set_param command /usr/local/sbin/pucknet watch
    procd_set_param respawn
    procd_close_instance
}
PNSERVICE
    "$PN_SERVICE" enabled || "$PN_SERVICE" enable
    "$PN_SERVICE" restart >/dev/null 2>&1 || true     # the helper just placed may be new; watch keeps nothing
    owrt_keep pucknet "$PN_DIR/" "$PN_HELPER" "$PN_HOOK" "$PN_NFT/dstnat/30-pucknet.nft" \
        "$PN_NFT/forward/30-pucknet.nft" "$PN_SERVICE" '/etc/rc.d/*pucknet'
    fw_commit
    # A reload, not ifup: ifup takes it down and up even unchanged, dropping a box joined now.
    # netifd restarts it only when its config changed (then the hook rejoins), and it's
    # brought up only when it isn't.
    ubus call network reload >/dev/null 2>&1 || true
    [ "$(ubus call network.interface.pucknet status 2>/dev/null | jsonfilter -e '@.up' 2>/dev/null)" = true ] \
        || ubus call network.interface.pucknet up >/dev/null 2>&1 || true
    log "pucknet: slot $ps, 10.102.0.$ps ($(pn_field 4), $(pn_field 5))"
}

# owrt_pucknet_undo <the other tool's helper>: a tool going. pucknet stays while the other
# tool is on the box (its helper there); the last one takes it all. The slot stays the box's.
owrt_pucknet_undo() {
    if [ -x "$1" ]; then log "kept: pucknet, the other tool's too"; return 0; fi
    uci -q get network.pucknet >/dev/null || [ -d "$PN_DIR" ] || return 0
    ifdown pucknet >/dev/null 2>&1 || true
    for pp in $(uci -q show network | sed -n 's/^network\.\([^.=]*\)=wireguard_pucknet$/\1/p'); do uci delete "network.$pp"; done
    uci -q delete network.pucknet || true
    uci -q delete network.pucknet_none || true
    uci commit network
    for pw in pn_zone pn_fwd_lan pn_port_wan pn_port_lan; do uci -q delete "firewall.$pw" || true; done
    uci commit firewall
    if uci -q get dropbear.pn >/dev/null; then
        uci delete dropbear.pn; uci commit dropbear; /etc/init.d/dropbear restart >/dev/null 2>&1 || true
    fi
    if [ -x "$PN_SERVICE" ]; then "$PN_SERVICE" stop >/dev/null 2>&1 || true; "$PN_SERVICE" disable; rm -f "$PN_SERVICE"; fi
    rm -rf "${PN_DIR:?}" /var/run/pucknet
    rm -f "$PN_HELPER" "$PN_HOOK" "$PN_NFT/dstnat/30-pucknet.nft" "$PN_NFT/forward/30-pucknet.nft" "${KEEP_DIR:?}/pucknet"
    /etc/init.d/firewall reload >/dev/null 2>&1
    log "pucknet gone (its slot stays this box's: pucknet revoke retires it)"
}
