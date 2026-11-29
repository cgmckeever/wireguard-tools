#!/bin/sh
# router.sh <step> [args]: an OpenWrt router's side of wrt (WireGuard routing). Runs as
# root. bin/wrt-ctl streams it after the settings it needs and openwrt-lib.sh (what
# OpenWrt targets share).
#
# Steps (each is safe to run again):
#   check                 what's on the router, and anything that would clash (reads only)
#   init                  the packages (WireGuard; Travelmate with WANT_WIFI=1; LuCI's pages
#                         when LuCI is there), then the network restarts once for WireGuard.
#                         With no uplink yet, first WIFI_LIST's first network, by itself
#   sync                  TUNNELS (the device's configs) become the router's wg_* tunnels, in
#                         zone wr_tun; ones no longer there go; the router's own DNS through
#                         the tunnel in use; the services and hook
#   names                 "<tunnel> <key fingerprint> <description>" for each of wrt's
#                         tunnels (reads only: wrt-ctl keeps their names)
#   status | use <tunnel>|none | killswitch [on|off]   the installed wrt helper's
#   wifi-list | wifi-add | wifi-sync | wifi-remove | wifi-foreign   Wi-Fi, through Travelmate
#   ap-list | ap-sync | ap-use   the access points the box broadcasts (AP_LIST, AP_SSID)
#   undo                  every wrt tunnel, zone, forwarding, rule and service (and what an
#                         older wrt switched off of the router's, as it was); Wi-Fi stays
#
# wrt changes only what's its own: its tunnels (interfaces wg_* whose peer it described,
# "wrt: ..."), uci sections named wr_*, and /etc/wrt. Everything else is read, never
# written: the kill switch is wrt's own rules, put ahead of the router's.

log() { printf '==> %s\n' "$*" >&2; }
die() { printf 'router.sh: %s\n' "$*" >&2; exit 1; }
need() { for v in "$@"; do eval "x=\${$v:-}"; [ -n "$x" ] || die "$v is not set"; done; }
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILED=1; }
FAILED=0

# put <mode> <path>: stdin to <path> if it differs.
put() {
    mkdir -p "$(dirname "$2")"
    # Beside it, so the move is a rename; a dot file, which hotplug's and init's lists skip.
    tmp=$(mktemp "$(dirname "$2")/.$(basename "$2").XXXXXX")
    cat > "$tmp" || { rm -f "$tmp"; return 1; }
    if [ -f "$2" ] && cmp -s "$tmp" "$2"; then rm -f "$tmp"; chmod "$1" "$2"; return 0; fi
    chmod "$1" "$tmp"; mv -f "$tmp" "$2"; log "wrote $2"
}
uplink() { ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i+1); exit}}' | head -n 1 | grep . || echo none; }

# openwrt-lib.sh's names for wrt.
OWN=wr OWNER=wrt CTL=wrt-ctl THING=router OWN_DIR=/etc/wrt
DIR=/etc/wrt
TABLE=2600                      # wrt's routing table: the tunnel in use's routes, for the LAN only
HELPER=/usr/local/sbin/wrt
HOTPLUG=/etc/hotplug.d/iface/91-wrt
DNS_NFT=/usr/share/nftables.d/chain-pre/mangle_output/91-wrt-dns.nft   # fw4 includes it itself
MARK=0x2600                     # the router's own DNS, marked to look up wrt's table

# tunnels: wrt's tunnels: interfaces named wg_*, whose peer wrt described ("wrt: ..."), so a
# wg_ interface made by hand is never taken for one.
tunnels() {
    uci -q show network | sed -n "s/^network\.\(wg_[^.]*\)=interface$/\1/p" | while read -r t; do
        # if, not &&: this loop is a pipeline's last part, whose status is its last pass's.
        # Under set -e dash ends the run on it when a foreign wg_* is listed last (sync's
        # mine=$(tunnels)); OpenWrt's ash carries on, but the script is plain sh.
        if uci -q get "network.${t}_peer.description" 2>/dev/null | grep -q '^wrt: '; then echo "$t"; fi
    done
    return 0
}

helper() { [ -x "$HELPER" ] || die "$HELPER is missing (wrt-ctl sync installs it)"; "$HELPER" "$@"; }

# The kill switch (the wrt helper switches it): wrt's rule wr_tun_ok lets the LAN into a
# tunnel, and wr_block, after it, rejects whatever else the LAN sends on while it's on:
# to any zone, so every uplink is covered whatever zone it's in. Its forwarding wr_bypass (lan -> wan, where every uplink is) lets the LAN out
# while it's off.
# ks_state: 1 on, 0 off; an install before the block rules had only wr_bypass, off for on.
ks_state() {
    if uci -q get firewall.wr_block >/dev/null; then [ "$(uci -q get firewall.wr_block.enabled)" = 1 ] && echo 1 || echo 0
    elif [ "$(uci -q get firewall.wr_bypass.enabled)" = 0 ]; then echo 1
    else echo 0; fi
}

# kill_rules <state>: wr_tun_ok and wr_block, the firewall's first two rules, so no rule
# or forwarding of the router's own lets the LAN out ahead of them.
kill_rules() {
    ! uci -q get firewall.wr_block_up >/dev/null || { uci delete firewall.wr_block_up; FW_CHANGED=1; }   # an older wrt's
    if ! uci -q get firewall.wr_block >/dev/null || [ "$(uci -q get firewall.wr_block.dest)" != '*' ]; then
        uci -q delete firewall.wr_block || true
        uci set firewall.wr_block=rule
        uci set "firewall.wr_block.name=wrt: kill switch, the LAN anywhere but a tunnel"
        uci set firewall.wr_block.src=lan
        uci set "firewall.wr_block.dest=*"
        uci set firewall.wr_block.proto=all
        uci set firewall.wr_block.target=REJECT
        uci set "firewall.wr_block.enabled=$1"
        FW_CHANGED=1
    fi
    if ! uci -q get firewall.wr_tun_ok >/dev/null; then
        uci set firewall.wr_tun_ok=rule
        uci set "firewall.wr_tun_ok.name=wrt: the LAN into a tunnel"
        uci set firewall.wr_tun_ok.src=lan
        uci set firewall.wr_tun_ok.dest=wr_tun
        uci set firewall.wr_tun_ok.proto=all
        uci set firewall.wr_tun_ok.target=ACCEPT
        FW_CHANGED=1
    fi
    # First and second among the rules, put back there if anything moved ahead of them.
    first=$(uci -q show firewall | awk -F'[.=]' '$3 == "rule" {print $2}' | head -n 2 | tr '\n' ' ')
    if [ "$first" != "wr_tun_ok wr_block " ]; then
        uci reorder firewall.wr_block=0; uci reorder firewall.wr_tun_ok=0; FW_CHANGED=1
    fi
}

# bypass <section> <to zone> <state>: wrt's way straight out, off while the kill switch is on.
bypass() {
    uci -q get "firewall.$1" >/dev/null && return 0
    fw_forward "$1" lan "$2"
    [ "$3" = 0 ] || uci set "firewall.$1.enabled=0"
}

# restore_lan_wan: an install before the block rules switched the router's own LAN-to-wan
# paths off for the kill switch, noting how they were: put them back (once).
restore_lan_wan() {
    [ -f "$DIR/lan-wan-was" ] || return 0
    seen=" "
    while read -r s was; do
        # Only a section's first note is how it was (a later one, from a second
        # killswitch on, saw it already off).
        case "$seen" in *" $s "*) continue ;; esac
        seen="$seen$s "
        uci -q get "firewall.$s" >/dev/null || continue
        if [ "$was" = - ]; then uci -q delete "firewall.$s.enabled" || true; else uci set "firewall.$s.enabled=$was"; fi
        log "firewall $s as it was"
    done < "$DIR/lan-wan-was"
    rm -f "$DIR/lan-wan-was"
    FW_CHANGED=1
}

# --- init ---

do_init() {
    owrt_wifi_bootstrap             # no uplink yet: wifi.conf's first network, by itself
    pkg_add wireguard-tools kmod-wireguard
    [ "${WANT_WIFI:-}" != 1 ] || pkg_add curl travelmate
    if [ -d /www/luci-static ]; then
        pkg_add luci-proto-wireguard
        [ "${WANT_WIFI:-}" != 1 ] || pkg_add luci-app-travelmate
    fi
    [ "${WANT_WIFI:-}" != 1 ] || log "next: wrt-ctl wifi sync (Travelmate takes the Wi-Fi list over)"
    if ! has_proto wireguard; then
        ( sleep 1; /etc/init.d/network restart; sleep 3; wifi up ) </dev/null >/dev/null 2>&1 &
        log "init done; the network restarts in a second so netifd has WireGuard (back in about 30s)"
        return 0
    fi
    log "init done"
}

# --- sync: the device's configs as tunnels ---

# val <file> <key>: its first value; vals: all of them, one a line (comma lists split).
val() { tr -d '\r' < "$1" | sed -n "s/^$2 *= *//p" | sed 's/[[:space:]]*$//' | head -n 1; }
vals() { tr -d '\r' < "$1" | sed -n "s/^$2 *= *//p" | tr ',' '\n' | sed 's/^ *//; s/ *$//' | grep .; }

# conf_problem <file>: why a config can't be a tunnel ("" when it can): wrt-ctl checks the
# same before sending, so this is the router's own guard against a half-written tunnel.
conf_problem() {
    k='[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]='
    val "$1" PrivateKey | grep -qxE "$k" || { echo "no PrivateKey (or not a WireGuard key)"; return; }
    val "$1" PublicKey | grep -qxE "$k" || { echo "no PublicKey (or not a WireGuard key)"; return; }
    v=$(val "$1" PresharedKey); [ -z "$v" ] || printf '%s\n' "$v" | grep -qxE "$k" || { echo "a PresharedKey that's not a key"; return; }
    vals "$1" Address | grep -q . || { echo "no Address"; return; }
    vals "$1" AllowedIPs | grep -q . || { echo "no AllowedIPs"; return; }
    v=$(val "$1" Endpoint)
    case "$v" in *:[0-9]*) [ "${v##*:}" -ge 1 ] 2>/dev/null && [ "${v##*:}" -le 65535 ] || { echo "Endpoint's port isn't 1-65535"; return; } ;;
                 *) echo "no Endpoint host:port"; return ;; esac
    # What reaches uci: the settings and the header line (the description), not other comments.
    tr -d '\r' < "$1" | grep -E "^# wireguard-tools client: |^[[:space:]]*[^#[:space:]]" | grep -q "'" &&
        { echo "a ' in a setting or its header line (uci can't take that here)"; return; }
    return 0
}

apply_tunnel() {
    i="$1" f="$2" p="$1_peer"
    before=$(uci -q show "network.$i" || true; uci -q show "network.$p" || true)
    uci -q delete "network.$i" || true
    uci -q delete "network.$p" || true
    uci set "network.$i=interface"
    uci set "network.$i.proto=wireguard"
    uci set "network.$i.auto=0"                   # wrt use (and wrt-tunnel at boot) brings one up
    # Keys through uci batch's stdin (printf is the shell's own), never a command line.
    printf "set network.%s.private_key='%s'\n" "$i" "$(val "$f" PrivateKey)" | uci batch >/dev/null
    for a in $(vals "$f" Address); do uci add_list "network.$i.addresses=$a"; done
    for d in $(vals "$f" DNS); do uci add_list "network.$i.dns=$d"; done
    v=$(val "$f" MTU); [ -z "$v" ] || uci set "network.$i.mtu=$v"
    uci set "network.$p=wireguard_$i"
    desc=$(cat "${f%.conf}.desc" 2>/dev/null || true)
    uci set "network.$p.description=wrt: ${desc:-$i}"
    uci set "network.$p.public_key=$(val "$f" PublicKey)"
    v=$(val "$f" PresharedKey); [ -z "$v" ] || printf "set network.%s.preshared_key='%s'\n" "$p" "$v" | uci batch >/dev/null
    v=$(val "$f" Endpoint)
    if [ -n "$v" ]; then
        h=${v%:*}; h=${h#[}; h=${h%]}                 # an IPv6 endpoint is [address]:port
        uci set "network.$p.endpoint_host=$h"; uci set "network.$p.endpoint_port=${v##*:}"
    fi
    for a in $(vals "$f" AllowedIPs); do uci add_list "network.$p.allowed_ips=$a"; done
    # Its routes go into wrt's own table, not the main one: the main table (the uplink's
    # default route, the router's own traffic, the tunnel's way to its server) is never
    # touched, and the LAN's rule (wr_lan) sends only the LAN's traffic into the table.
    uci set "network.$p.route_allowed_ips=1"
    uci set "network.$i.ip4table=$TABLE"
    uci set "network.$i.ip6table=$TABLE"
    v=$(val "$f" PersistentKeepalive); [ -z "$v" ] || uci set "network.$p.persistent_keepalive=$v"
    after=$(uci -q show "network.$i" || true; uci -q show "network.$p" || true)
    uci -q get firewall.wr_tun_zone.network | tr ' ' '\n' | grep -qx "$i" || { uci add_list "firewall.wr_tun_zone.network=$i"; FW_CHANGED=1; }
    [ "$before" = "$after" ] || { log "tunnel $i: ${desc:-$i}"; CHANGED_TUNNELS="$CHANGED_TUNNELS $i"; }
}

drop_tunnel() {
    # Up, or on its way (pending): as the helper's coming(), so one mid-ifup goes down too.
    ! ubus call "network.interface.$1" status 2>/dev/null | grep -qE '"(up|pending)": true' || ifdown "$1"
    uci -q delete "network.$1" || true
    uci -q delete "network.$1_peer" || true
    if uci -q get firewall.wr_tun_zone.network | tr ' ' '\n' | grep -qx "$1"; then
        uci del_list "firewall.wr_tun_zone.network=$1"; FW_CHANGED=1
    fi
    rm -f "${DIR:?}/tunnels/${1:?}.conf" "$DIR/tunnels/$1.desc"
    log "tunnel $1 gone (its config isn't in the device's folder any more)"
    if [ "$(cat "$DIR/active" 2>/dev/null)" = "$1" ]; then
        echo none > "$DIR/active"
        if [ "$(ks_state)" = 1 ]; then how="the kill switch is on, so the LAN has no internet"
        else how="the LAN goes straight out the uplink"; fi
        log "WARN: $1 was the tunnel in use: none is now ($how); ${CTL} use <tunnel> picks another"
    fi
}

do_sync() {
    # The helper's lock (use, up, down, killswitch), for the whole sync: tunnels aren't brought
    # up or down under it while they're rebuilt. Its own calls to the helper don't wait.
    if [ -z "${WRT_LOCKED:-}" ] && command -v flock >/dev/null; then
        export WRT_LOCKED=1
        mkdir -p /var/run; exec 9> /var/run/wrt.lock
        flock 9
    elif [ -z "${WRT_LOCKED:-}" ]; then
        log "WARN: no flock here: sync runs without the helper's lock (a use at the same time could race it)"
    fi
    pkg_add wireguard-tools kmod-wireguard
    has_proto wireguard || die "netifd doesn't have WireGuard yet: run wrt-ctl init (it restarts the network once), then this again"
    mkdir -p "$DIR/tunnels"; chmod 700 "$DIR" "$DIR/tunnels"
    rm -f "$DIR"/tunnels/*.new
    # TUNNELS: "@@@ <tunnel> <description>" lines, each followed by its config (private key
    # and all); empty: no configs left, so every tunnel goes.
    printf '%s\n' "$TUNNELS" | awk -v d="$DIR/tunnels" '
        /^@@@ / && $2 ~ /^wg_[a-z0-9_]+$/ {f = d "/" $2 ".conf.new"; printf "" > f
                 s = $0; sub(/^@@@ [^ ]* ?/, "", s); print s > (d "/" $2 ".desc.new"); close(d "/" $2 ".desc.new"); next}
        f {print >> f}'
    TUNNELS=""
    wanted="" mine=$(tunnels)
    for n in "$DIR"/tunnels/*.conf.new; do
        [ -e "$n" ] || continue
        t=$(basename "$n" .conf.new); wanted="$wanted $t"
        # A wg_ interface that isn't wrt's is never replaced.
        if uci -q get "network.$t" >/dev/null && ! printf '%s\n' "$mine" | grep -qx "$t"; then
            rm -f "$DIR"/tunnels/*.new
            die "the router has its own $t (not wrt's): rename or retire it, then sync again (nothing was changed)"
        fi
    done
    # Every config checked before any tunnel is touched: a bad one stops the sync with the
    # router's tunnels as they were.
    for t in $wanted; do
        why=$(conf_problem "$DIR/tunnels/$t.conf.new")
        [ -z "$why" ] || { rm -f "$DIR"/tunnels/*.new; die "the config for $t won't do: $why (nothing was changed)"; }
    done
    # From here, a stop before the commits takes back what uci has staged (network, firewall):
    # a working tunnel isn't left half rebuilt.
    trap '[ "$?" = 0 ] || { uci revert network; uci revert firewall; log "stopped: uci changes taken back"; }' EXIT
    for t in $wanted; do
        for x in conf desc; do chmod 600 "$DIR/tunnels/$t.$x.new"; mv -f "$DIR/tunnels/$t.$x.new" "$DIR/tunnels/$t.$x"; done
    done
    # The zone the tunnels are in, and the LAN's ways out: into a tunnel, and straight out
    # (wr_bypass), with the kill switch's rule (wr_block) ahead of everything. uci notes a
    # set even to the same value, so the firewall is compared whole at the end.
    fw_was=$(uci -q show firewall || true)
    ks=$(ks_state)
    fw_zone wr_tun_zone wr_tun REJECT
    uci set firewall.wr_tun_zone.masq=1
    uci set firewall.wr_tun_zone.mtu_fix=1
    fw_forward wr_fwd_lan lan wr_tun
    kill_rules "$ks"
    bypass wr_bypass wan "$ks"
    owrt_uplink_migrate              # an older wrt's own uplink zone wr_up: into wan
    restore_lan_wan
    lan_rule
    DNS_CHANGED=0
    dns_rule
    CHANGED_TUNNELS=""
    for t in $wanted; do apply_tunnel "$t" "$DIR/tunnels/$t.conf"; done
    for t in $(tunnels); do
        case " $wanted " in *" $t "*) ;; *) drop_tunnel "$t" ;; esac
    done
    # The device network (# device-network: in the configs): ssh and ping into the router
    # through a tunnel, as wgt's other devices reach each other.
    net=$(sed -n 's/^# device-network: //p' "$DIR"/tunnels/*.conf 2>/dev/null | head -n 1)
    for r in "wr_devnet_ssh tcp 22" "wr_devnet_ping icmp -"; do
        set -- $r
        uci -q delete "firewall.$1" || true
        [ -n "$net" ] || continue
        uci set "firewall.$1=rule"
        uci set "firewall.$1.name=wrt: $2 from the device network"
        uci set "firewall.$1.src=wr_tun"
        uci set "firewall.$1.src_ip=$net"
        uci set "firewall.$1.proto=$2"
        if [ "$3" = - ]; then uci set "firewall.$1.icmp_type=echo-request"; else uci set "firewall.$1.dest_port=$3"; fi
        uci set "firewall.$1.target=ACCEPT"
    done
    if [ "$fw_was" = "$(uci -q show firewall || true)" ]; then uci revert firewall; FW_CHANGED=0
    else FW_CHANGED=1; fi
    uci commit network
    [ "$DNS_CHANGED" = 0 ] || FW_CHANGED=1
    if [ "$FW_CHANGED" = 1 ]; then uci commit firewall; /etc/init.d/firewall reload >/dev/null 2>&1; FW_CHANGED=0; fi
    trap - EXIT                      # committed: nothing staged to take back
    ubus call network reload
    active=$(cat "$DIR/active" 2>/dev/null || echo none)
    case " $CHANGED_TUNNELS " in
        *" $active "*)
            if [ -e /var/run/wrt.stopped ]; then log "the tunnel in use ($active) changed; wrt-tunnel is stopped, so it stays down"
            else log "the tunnel in use ($active) changed: bringing it up again"; ifup "$active"; fi ;;
    esac
    services
    helper killswitch apply          # held off with no tunnels; as chosen again with one
    if [ -n "$wanted" ]; then log "tunnels:$wanted (wrt-ctl use <tunnel> brings one up)"
    else log "no tunnels (no configs in the device's folder)"; fi
}

# lan_rule: what arrives from the LAN looks up wrt's table first (empty with no tunnel up:
# then the main table, where the kill switch decides). By incoming interface, not source
# address: the router's own replies to the LAN carry a LAN address too, and must stay home.
# dns_rule: the router's own DNS (dnsmasq asking upstream for the LAN) goes through the
# tunnel in use too: fw4 marks it (DNS_NFT, in its mangle_output chain), and the rules
# wr_dns/wr_dns6 send marked traffic to wrt's table. With no tunnel up the table is empty
# and DNS goes out the uplink as before (a hotel's login page needs that).
dns_rule() {
    was=$(cat "$DNS_NFT" 2>/dev/null || true)
    printf 'meta l4proto { tcp, udp } th dport 53 meta mark set %s comment "wrt: the router'"'"'s DNS through the tunnel in use"\n' "$MARK" \
        | put 644 "$DNS_NFT"
    [ "$was" = "$(cat "$DNS_NFT")" ] || DNS_CHANGED=1
    for r in wr_dns:rule wr_dns6:rule6; do
        x=${r%:*} kind=${r#*:}
        [ "$(uci -q get "network.$x")" = "$kind" ] && [ "$(uci -q get "network.$x.mark")" = "$MARK" ] && continue
        uci -q delete "network.$x" || true
        uci set "network.$x=$kind"
        uci set "network.$x.mark=$MARK"
        uci set "network.$x.lookup=$TABLE"
        uci set "network.$x.priority=$((TABLE - 1))"
        log "the router's own DNS looks up wrt's table $TABLE first ($kind)"
    done
}

# IPv6 the same (wr_lan6), so it can't go around the tunnel.
lan_rule() {
    for r in wr_lan:rule wr_lan6:rule6; do
        x=${r%:*} kind=${r#*:}
        [ "$(uci -q get "network.$x")" = "$kind" ] && [ "$(uci -q get "network.$x.in")" = lan ] \
            && [ -z "$(uci -q get "network.$x.src")" ] && continue
        uci -q delete "network.$x" || true
        uci set "network.$x=$kind"
        uci set "network.$x.in=lan"
        uci set "network.$x.lookup=$TABLE"
        uci set "network.$x.priority=$TABLE"
        log "what arrives from the LAN looks up wrt's table $TABLE first ($kind)"
    done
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
# internet only through a tunnel), Stop turns it off; Enabled while it's on. It keeps its
# state across reboots in the firewall's settings, so boot does nothing.
START=19
boot() { :; }
start() { /usr/local/sbin/wrt killswitch on; }
stop() { /usr/local/sbin/wrt killswitch off; }
shutdown() { :; }
EOF
    /etc/init.d/wrt-tunnel enabled || /etc/init.d/wrt-tunnel enable
    if [ "$(ks_state)" = 1 ]; then /etc/init.d/wrt-killswitch enable; else /etc/init.d/wrt-killswitch disable; fi
    put 755 "$HOTPLUG" <<'EOF'
#!/bin/sh
# wrt: when an uplink comes up, the tunnel in use comes back if it's down (its endpoint may
# not have resolved at boot), unless wrt-tunnel is disabled or stopped.
[ "$ACTION" = ifup ] || exit 0
case "$INTERFACE" in wg_*|loopback|lan) exit 0 ;; esac
/etc/init.d/wrt-tunnel enabled && [ ! -e /var/run/wrt.stopped ] || exit 0
a=$(cat /etc/wrt/active 2>/dev/null || echo none)
[ "$a" != none ] || exit 0
ubus call "network.interface.$a" status 2>/dev/null | grep -qE '"(up|pending)": true' || /usr/local/sbin/wrt up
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
    uci -q show firewall | grep -q "\.name='wan'" && pass "firewall zone wan" || clash "no wan firewall zone: wrt's way straight out (wr_bypass) uses it"
    for s in $(uci -q show network | sed -n "s/^network\.\([^.=]*\)\.proto='wireguard'$/\1/p"); do
        case "$s" in
            wg_*) if tunnels | grep -qx "$s"; then info "wrt's tunnel $s"; continue; fi
                  takes=""; ! owrt_takes_default "$s" || takes=1
                  if [ -n "$takes" ]; then clash "WireGuard $s isn't wrt's, takes the default route, and has a name wrt's tunnels use: retire or rename it"
                  else info "WireGuard $s (not wrt's): doesn't take the default route; sync won't replace it (a config that would be named $s is refused)"; fi ;;
            *) takes=""; ! owrt_takes_default "$s" || takes=1
               if [ -z "$takes" ]; then info "WireGuard $s (not wrt's): doesn't take the default route"
               elif [ "$(uci -q get "network.$s.auto")" = 0 ]; then info "WireGuard $s (not wrt's): takes the default route, off at boot"
               else warn "WireGuard $s (not wrt's) takes the default route and comes up at boot: with a wrt tunnel up too, they'd fight over it (set it auto 0)"; fi ;;
        esac
    done
    others=$(owrt_wifi_foreign | awk '{printf "%s%s", s, $0; s = ", "}')
    [ -z "$others" ] || info "the router's own Wi-Fi stations: $others (once the box's wifi.conf is synced, Travelmate switches them on and off)"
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
    uci -q delete network.wr_lan6 || true
    uci -q delete network.wr_dns || true
    uci -q delete network.wr_dns6 || true
    uci commit network
    rm -f "${DNS_NFT:?}"
    restore_lan_wan
    for s in wr_tun_zone wr_fwd_lan wr_bypass wr_block wr_block_up wr_tun_ok wr_devnet_ssh wr_devnet_ping wr_fwd_up_tun; do uci -q delete "firewall.$s" || true; done
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1
    for x in wrt-tunnel wrt-killswitch; do [ ! -x "/etc/init.d/$x" ] || { "/etc/init.d/$x" disable; rm -f "/etc/init.d/$x"; }; done
    rm -f "${HOTPLUG:?}" "${HELPER:?}" /usr/local/sbin/wrt-status /www/luci-static/resources/view/wrt.js \
          /usr/share/luci/menu.d/luci-app-wrt.json /usr/share/rpcd/acl.d/luci-app-wrt.json
    rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache "${DIR:?}/tunnels" "$DIR/active" "$DIR/killswitch"
    [ ! -x /etc/init.d/rpcd ] || /etc/init.d/rpcd reload
    ubus call network reload
    ! uci -q show travelmate 2>/dev/null | grep -Eq '^travelmate\.(owrt|tpk|wr)_up_' || log "kept: the box's Wi-Fi (Travelmate's owrt_up_*; wifi remove all takes it)"
    log "undone"
}

main() {
    set -eu
    umask 077
    [ "$(id -u)" = 0 ] || die "run as root"
    : "${WIFI_SSID:=}" "${WIFI_PSK:=}" "${WIFI_LIST:=}" "${AP_LIST:=}" "${AP_SSID:=}" "${TUNNELS:=}" "${WANT_WIFI:=}"
    FW_CHANGED=0
    step="${1:-}"; [ $# -gt 0 ] && shift
    case "$step" in
        check) do_check ;;
        init) do_init ;;
        sync) do_sync ;;
        # "<tunnel> <key fingerprint> <description>": the fingerprint is the first 16 hex of
        # the private key's SHA-256 (never the key), how wrt-ctl knows a config it has
        # whatever its name now.
        names) for t in $(tunnels); do
                   fp=$(uci -q get "network.$t.private_key" | sha256sum | cut -c1-16)
                   echo "$t ${fp:--} $(uci -q get "network.${t}_peer.description")"
               done ;;
        status) helper status ;;
        use) helper use "${1:-}" ;;
        killswitch) helper killswitch "${1:-}" ;;
        wifi-list) owrt_wifi_list ;;
        wifi-add) owrt_wifi_add ;;
        wifi-sync) owrt_wifi_sync ;;
        wifi-remove) owrt_wifi_remove ;;
        wifi-foreign) owrt_wifi_foreign ;;
        ap-list) owrt_ap_list ;;
        ap-sync) owrt_ap_sync ;;
        ap-use) owrt_ap_use ;;
        undo) do_undo ;;
        *) die "unknown step '$step' (see the top of router.sh)" ;;
    esac
}

main "$@" < /dev/null
