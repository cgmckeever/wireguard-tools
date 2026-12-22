# puck-debian.sh: puck.sh's target for Debian and Raspberry Pi OS (Bookworm or later):
# apt, systemd, wg-quick, NetworkManager, unbound. The functions puck-lib.sh lists.

export DEBIAN_FRONTEND=noninteractive
DISPATCHER=/etc/NetworkManager/dispatcher.d/90-tunnel-puck
NM_CONNS=/etc/NetworkManager/system-connections
# unbound: tunnel-puck.conf for the puck itself, and tunnel-puck-<n>.conf for each
# tpk link's clients (their gateway redirects their port 53 to the puck's end of it).
UNBOUND=/etc/unbound/unbound.conf.d/tunnel-puck

# start_or_restart <unit>: enable it; restart if a file changed, else start.
start_or_restart() {
    systemctl enable -q "$1"
    if [ "$CHANGED" = 1 ]; then systemctl restart "$1"; else systemctl start "$1"; fi
}

target_init() {
    log "updating packages (this can take a while)"
    apt-get update -q
    apt-get -y -q full-upgrade
    apt-get -y -q install unattended-upgrades curl
    echo 'unattended-upgrades unattended-upgrades/enable_auto_updates boolean true' | debconf-set-selections
    dpkg-reconfigure -f noninteractive unattended-upgrades

    if ! grep -q '^RuntimeWatchdogSec=15$' /etc/systemd/system.conf; then
        sed -i 's/^#\{0,1\}RuntimeWatchdogSec=.*/RuntimeWatchdogSec=15/' /etc/systemd/system.conf
        grep -q '^RuntimeWatchdogSec=15$' /etc/systemd/system.conf || echo 'RuntimeWatchdogSec=15' >> /etc/systemd/system.conf
        log "hardware watchdog on from the next reboot"
    fi

    if [ -n "$CF_TOKEN" ]; then cloudflared_setup
    else log "no CF_TOKEN (SSH_CLOUDFLARE is empty): no cloudflared, so no emergency door"; fi
    log "init done. Reboot once so the watchdog starts: tpk-ctl reboot"
}

# cloudflared, the emergency door: SSH through Cloudflare that doesn't depend on the link.
cloudflared_setup() {
    if ! command -v cloudflared >/dev/null; then
        log "installing cloudflared from Cloudflare's apt repository"
        install -d -m 0755 /usr/share/keyrings
        curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
        chmod 644 /usr/share/keyrings/cloudflare-main.gpg
        echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
            > /etc/apt/sources.list.d/cloudflared.list
        chmod 644 /etc/apt/sources.list.d/cloudflared.list
        apt-get update -q
        apt-get -y -q install cloudflared
    fi

    # The token lives in a root-only file the unit reads, never on a command line.
    put 600 /etc/cloudflared/tunnel-puck.env <<EOF    # a heredoc, not a pipe: a new token alone must restart the unit
TUNNEL_TOKEN=$CF_TOKEN
EOF
    put 644 /etc/systemd/system/tunnel-puck-cloudflared.service <<EOF
[Unit]
Description=tunnel-puck: Cloudflare Tunnel for admin SSH
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/cloudflared/tunnel-puck.env
ExecStart=$(command -v cloudflared) --no-autoupdate tunnel run
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    start_or_restart tunnel-puck-cloudflared.service
}

target_link_setup() {
    apt-get -y -q install wireguard-tools iptables >/dev/null
    put 644 /etc/sysctl.d/99-tunnel-puck.conf <<'EOF'
net.ipv4.ip_forward=1
EOF
    sysctl -q --system
    target_files
}

target_files() {
    # At power-on DHCP or DNS may not be ready: keep retrying instead of staying down.
    put 644 /etc/systemd/system/wg-quick@.service.d/tunnel-puck-retry.conf <<'EOF'
[Unit]
StartLimitIntervalSec=0

[Service]
Restart=on-failure
RestartSec=30
EOF
    systemctl daemon-reload
    # When a network comes or goes (ethernet unplugged, Wi-Fi joined), move the exit
    # rules to the new uplink, so no reboot is needed.
    if [ -d "${DISPATCHER%/*}" ]; then
        put 755 "$DISPATCHER" <<'EOF'
#!/bin/sh
# tunnel-puck: when a network comes or goes, move the exit rules to the current uplink.
# tunnel-puck's own WireGuard interfaces (wgpk*) coming up aren't a network change: wg-quick
# runs their exit itself. Another WireGuard interface (one taking the default route) is.
case "$1" in wgpk*|pucknet) exit 0 ;; esac
case "$2" in up|down|dhcp4-change) /usr/local/sbin/tunnel-puck-exit refresh 2>&1 | logger -t tunnel-puck-exit ;; esac
EOF
    else
        log "no NetworkManager: after the puck changes networks, reboot it so the exit follows"
    fi
}

target_wg_apply() { start_or_restart "wg-quick@$1"; }
target_wg_ensure() { systemctl enable -q --now "wg-quick@$1"; }
target_wg_restart() {
    systemctl restart "wg-quick@$1"
    journalctl -q -u "wg-quick@$1" -n 20 --no-pager | grep 'tunnel-puck-exit:' | tail -n 1 >&2 || true
}
target_wg_down() { systemctl disable -q --now "wg-quick@$1" 2>/dev/null || true; }

target_dns() {
    apt-get -y -q install unbound >/dev/null
    CHANGED=0
    put 644 "$UNBOUND.conf" <<EOF
# tunnel-puck: answers DNS for puck-exit clients (each link's: $UNBOUND-<n>.conf)
server:
    interface: 127.0.0.1
    ip-freebind: yes
    access-control: 127.0.0.0/8 allow
EOF
    put 644 "$UNBOUND-$LINK_N.conf" <<EOF
# tunnel-puck: DNS for the puck-exit clients of $PK_IF
server:
    interface: $PUCK_LINK
    access-control: $LINK_NET allow
EOF
    unbound-checkconf >/dev/null
    start_or_restart unbound
}

# --- Wi-Fi, through NetworkManager ---

target_has_wifi() { command -v nmcli >/dev/null; }
need_nm() { target_has_wifi || die "Wi-Fi needs NetworkManager (Debian Bookworm or later, e.g. Raspberry Pi OS)"; }

# Saved Wi-Fi connections, one per line: <device it's on, or empty>:<name>. Unescaped (-e no),
# the name last: it may hold a colon ("Cafe: Guest"), which -t would write as "\:".
wifi_conns() {
    nmcli -t -e no -f TYPE,DEVICE,NAME connection show |
        awk -F: '$1 == "802-11-wireless" {print substr($0, length($1) + 2)}'
}
target_wifi_names() { wifi_conns | cut -d: -f2- | paste -sd, - | sed 's/,/, /g'; }    # on one line

target_wifi_list() {
    need_nm
    up=$(uplink)
    printf 'uplink now: %s\n' "$up"
    list=$(wifi_conns)
    if [ -z "$list" ]; then echo "saved Wi-Fi: none (the puck uses ethernet only)"; return 0; fi
    echo "saved Wi-Fi (the puck joins any of these in range; ethernet wins when both work):"
    printf '%s\n' "$list" | while IFS= read -r line; do
        d=${line%%:*} n=${line#*:}            # read splits drop a name's trailing ":"
        if [ -z "$d" ]; then echo "  $n"; elif [ "$d" = "$up" ]; then echo "  $n  (connected: the uplink)"; else echo "  $n  (connected)"; fi
    done
}

# wifi_keyfile <ssid> <password or empty> <priority> [true|false]: write tunnel-puck's keyfile for a
# network (root-only, mode 600: the password never goes on a command line) and
# print its path. route-metric 600 keeps ethernet (100) first when both work; among
# networks in range, NetworkManager joins the highest autoconnect-priority (false: autoconnect off).
# kf_escape / kf_unescape: a keyfile value as NetworkManager reads it (a backslash is an escape,
# "\s" a leading space it would otherwise strip), and back.
# (& in gsub's replacement is the match: "&&" doubles a backslash in every awk; "\\\\" does only in BSD's.)
kf_escape() { printf '%s\n' "$1" | awk '{gsub(/\\/, "&&"); if (substr($0, 1, 1) == " ") $0 = "\\s" substr($0, 2); print}'; }
kf_unescape() {
    awk '{o = ""; for (i = 1; i <= length($0); i++) { c = substr($0, i, 1)
          if (c == "\\" && i < length($0)) { i++; c = substr($0, i, 1); if (c == "s") c = " " }
          o = o c }; print o}'
}
# kf_id <file>: the network a keyfile is for (its id=, unescaped).
kf_id() { sed -n 's/^id=//p' "$1" | head -n 1 | kf_unescape; }

wifi_keyfile() {
    case "$1" in *"
"*|'') die "a network name can't be empty or hold a line break" ;; esac
    file="$NM_CONNS/tunnel-puck-$(printf '%s' "$1" | tr -c 'A-Za-z0-9_-' _).nmconnection"
    # Two names can clean to one file ("Cafe 1", "Cafe!1"): the second gets its own, by checksum.
    if [ -e "$file" ] && [ "$(kf_id "$file")" != "$1" ]; then
        file="${file%.nmconnection}-$(printf '%s' "$1" | cksum | cut -d' ' -f1).nmconnection"
    fi
    id=$(kf_escape "$1") pk=$(kf_escape "$2")
    kf=$({
        printf '[connection]\nid=%s\ntype=wifi\nautoconnect=%s\nautoconnect-priority=%s\n\n' "$id" "${4:-true}" "$3"
        printf '[wifi]\nmode=infrastructure\nssid=%s\n\n' "$id"
        [ -z "$2" ] || printf '[wifi-security]\nkey-mgmt=wpa-psk\npsk=%s\n\n' "$pk"
        printf '[ipv4]\nmethod=auto\nroute-metric=600\n\n[ipv6]\nmethod=auto\n'
    })
    put 600 "$file" <<EOF    # never piped into put (its CHANGED); the password stays off any command line
$kf
EOF
    echo "$file"
}

# active_dev <connection name>: the device it's up on, if any. Unescaped (-e no) and the device
# first: a name may hold a colon ("Cafe: Guest"), which -t would write as "\:".
active_dev() { nmcli -t -e no -f DEVICE,NAME connection show --active | N="$1" awk -F: 'substr($0, length($1) + 2) == ENVIRON["N"] {print $1; exit}'; }

target_wifi_foreign() { :; }    # NetworkManager keeps the others: nothing is switched off

# target_wifi_export: tunnel-puck's saved networks (its keyfiles; others, like the image's,
# aren't the list's), as owrt_wifi_export prints them.
target_wifi_export() {
    need_nm
    up=$(uplink)
    for f in "$NM_CONNS"/tunnel-puck-*.nmconnection; do
        [ -e "$f" ] || continue
        id=$(kf_id "$f"); psk=$(sed -n 's/^psk=//p' "$f" | head -n 1 | kf_unescape)
        en=1; [ "$(sed -n 's/^autoconnect=//p' "$f" | head -n 1)" != false ] || en=0
        dev=$(active_dev "$id")
        c=0; [ -z "$dev" ] || [ "$dev" != "$up" ] || c=1
        printf 'WIFI\t%s\t%s\t%s::%s\n' "$en" "$c" "$id" "$psk"
    done
}
target_ap() { die "access points (ap.conf) are for OpenWrt boxes: this puck only joins Wi-Fi"; }
target_https() { die "https is for OpenWrt boxes (LuCI's web page): this puck has none"; }
target_jump_dns() { [ -z "$1" ] && { echo "DNS=off"; return 0; }; die "a Pi puck has no resolver for its jumps: their DNS goes out as the device asked (Puck DNS is OpenWrt's)"; }

target_wifi_add() {
    need_nm; need WIFI_SSID
    wifi_keyfile "$WIFI_SSID" "$WIFI_PSK" 0 >/dev/null
    WIFI_PSK=""
    nmcli connection reload
    log "saved Wi-Fi '$WIFI_SSID': the puck joins it when it's in range (ethernet still wins when both work)"
}

# target_wifi_sync: tunnel-puck's saved networks become WIFI_LIST, in its order (a line
# starting with ! is saved with autoconnect off: never joined by itself). Networks
# saved some other way (by the OS image's installer) are left alone; one this would remove
# is kept while it's the puck's uplink.
target_wifi_sync() {
    need_nm
    up=$(uplink) keep="" prio=100
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        auto=true; case "$line" in '!'*) auto=false line=${line#!} ;; esac
        keep="$keep
$(wifi_keyfile "${line%%::*}" "${line#*::}" "$prio" "$auto")"
        if [ "$auto" = true ]; then log "Wi-Fi '${line%%::*}': priority $prio"
        else log "Wi-Fi '${line%%::*}': priority $prio, off (saved, never joined)"; fi
        prio=$((prio - 1))
    done <<EOF
$WIFI_LIST
EOF
    WIFI_LIST=""
    for f in "$NM_CONNS"/tunnel-puck-*.nmconnection; do
        [ -e "$f" ] || continue
        printf '%s\n' "$keep" | grep -qxF -- "$f" && continue
        id=$(kf_id "$f")
        dev=$(active_dev "$id")
        if [ -n "$dev" ] && [ "$dev" = "$up" ]; then
            log "kept Wi-Fi '$id', not in the list, because it's the puck's uplink right now: plug in ethernet and sync again"
            continue
        fi
        rm -f "$f"; log "removed Wi-Fi '$id' (not in the list)"
    done
    nmcli connection reload
}

target_wifi_remove() {
    need_nm; need WIFI_SSID
    up=$(uplink) list=$(wifi_conns) found=""
    # First make sure none of them is the connection the puck is using right now.
    while IFS= read -r line; do
        d=${line%%:*} n=${line#*:}
        [ -n "$n" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$n" = "$WIFI_SSID" ] || continue
        found=1
        [ -z "$d" ] || [ "$d" != "$up" ] || die "'$n' is the puck's uplink right now: plug in ethernet first, then run this again"
    done <<EOF
$list
EOF
    [ -n "$found" ] || { log "no saved Wi-Fi named '$WIFI_SSID' (tpk-ctl wifi lists them)"; return 0; }
    while IFS= read -r line; do
        d=${line%%:*} n=${line#*:}
        [ -n "$n" ] || continue
        [ "$WIFI_SSID" = all ] || [ "$n" = "$WIFI_SSID" ] || continue
        nmcli connection delete id "$n" >/dev/null
        log "removed Wi-Fi '$n'"
    done <<EOF
$list
EOF
}

target_check() {
    . /etc/os-release
    pass "${PRETTY_NAME:-Linux}"
    command -v systemctl >/dev/null && pass "systemd" || fail "no systemd: puck.sh's Debian target needs it"
    if command -v nmcli >/dev/null; then pass "NetworkManager (Wi-Fi)"
    else printf 'INFO  no NetworkManager: no Wi-Fi steps, and the exit follows a new network only after a reboot\n'; fi
    if dpkg -l wireguard-tools 2>/dev/null | grep -q '^ii'; then pass "wireguard-tools"
    else printf 'INFO  link installs wireguard-tools and iptables\n'; fi
    printf 'INFO  the ethernet port is the uplink\n'
    return "$FAILED"
}

# A Pi's ethernet is its uplink already (its LAN is the friend's network).
# target_box_lan: a Pi has no LAN of its own to address: it's a guest on the one it joins.
target_box_lan() { die "a Pi puck has no LAN of its own: its address is the network's it joins (lan is for OpenWrt)"; }

target_port() {
    case "${1:-}" in
        '') echo "PORT=wan" ;;
        *) die "a Debian puck's ethernet port is its uplink already: nothing to move" ;;
    esac
}

# --- tests and undo ---

target_test_cloudflared() {
    if systemctl cat tunnel-puck-cloudflared.service >/dev/null 2>&1; then
        check "cloudflared (the emergency door) is running" "systemctl is-active -q tunnel-puck-cloudflared.service"
    elif [ -n "$SSH_CLOUDFLARE" ]; then
        fail "cloudflared isn't set up, but SSH_CLOUDFLARE is (tpk-ctl init)"
    else
        printf 'INFO  no cloudflared (SSH_CLOUDFLARE is empty): no emergency door if the links go down\n'
    fi
}

target_test_link_tpk() {
    # Listening on the link's address: unbound-host resolves in its own process, so it
    # passes whenever DNS works at all, even with nothing on the link.
    check "unbound answers on $PUCK_LINK" "ss -Hlun 'sport = :53' | grep -qF $PUCK_LINK:53"
}

# target_own_lan_setup: a Pi is a guest on the friend's LAN, with none of its own to reach.
target_own_lan_setup() {
    die "a Pi puck has no LAN of its own: the puck-LAN jump (JUMP_PUCKLAN) is for an OpenWrt puck that's also a router; JUMP_LANONLY reaches the LAN it's on"
}

target_undo_link() {
    if [ -f "$UNBOUND-$LINK_N.conf" ]; then rm -f "$UNBOUND-$LINK_N.conf"; systemctl restart unbound 2>/dev/null || true; fi
}

# --- pucknet: the link between the boxes (NETWORKS.md) ---
# A Pi has no LAN of its own: admin reach only (its address, no map; nothing forwarded to or
# from pucknet, as tunnel-puck turns forwarding on), and nothing to host (no LAN to join it
# from). wg-quick's pucknet, the helper's join and let-go from NetworkManager's dispatcher,
# and its minute check as a service (pucknet-watch.service: pucknet watch).
PN_DIR=/etc/pucknet
PN_HELPER=/usr/local/sbin/pucknet
PN_DISPATCHER=/etc/NetworkManager/dispatcher.d/91-pucknet
PN_UNIT=/etc/systemd/system/pucknet-watch.service

target_pucknet() {
    need PUCKNET_KEY PUCKNET_PSK PUCKNET_PEERS PUCKNET_PORT
    [ -x "$PN_HELPER" ] || die "$PN_HELPER is missing (the tool places it first)"
    mkdir -p "$PN_DIR"; chmod 700 "$PN_DIR"
    put 600 "$PN_DIR/key" <<EOF
$PUCKNET_KEY
EOF
    put 600 "$PN_DIR/psk" <<EOF
$PUCKNET_PSK
EOF
    put 600 "$PN_DIR/peers" <<EOF
$PUCKNET_PEERS
EOF
    ps=$(awk '$1 == "slot" {print $2}' "$PN_DIR/peers")
    case "$ps" in ''|*[!0-9]*) die "pucknet: the peers file has no slot line" ;; esac
    CHANGED=0
    conf=$({
        printf '[Interface]\nPrivateKey = %s\nListenPort = %s\nAddress = 10.102.0.%s/32\n' "$PUCKNET_KEY" "$PUCKNET_PORT" "$ps"
        echo "PostUp = ip route replace unreachable 10.102.0.0/16"
        echo "PostUp = iptables -I INPUT -i %i -j ACCEPT; iptables -I FORWARD -i %i -j DROP; iptables -I FORWARD -o %i -j DROP"
        echo "PostUp = /usr/local/sbin/pucknet rejoin </dev/null >/dev/null 2>&1 &"
        echo "PreDown = ip route del unreachable 10.102.0.0/16 || true"
        echo "PreDown = iptables -D INPUT -i %i -j ACCEPT; iptables -D FORWARD -i %i -j DROP; iptables -D FORWARD -o %i -j DROP"
        awk -v psk="$PUCKNET_PSK" '$1 == "peer" {
            printf "\n[Peer]\n# pucknet: slot %s\nPublicKey = %s\nPresharedKey = %s\nAllowedIPs = %s\n", $2, $3, psk, $4}' "$PN_DIR/peers"
    })
    # Not through a pipe: put's CHANGED (a restart for new peers) has to reach this shell.
    put 600 "$WG/pucknet.conf" <<EOF
$conf
EOF
    target_wg_apply pucknet                  # restarted only when it changed: a box joined now stays
    if [ -d "${PN_DISPATCHER%/*}" ]; then
        put 755 "$PN_DISPATCHER" <<'EOF'
#!/bin/sh
# pucknet: an uplink up: join through it (its gateway, then its DHCP server); down: let go
# of the boxes joined through it. Detached: the join waits for answers. (puck-debian.sh)
case "$1" in pucknet|wg*|lo|'') exit 0 ;; esac
case "$2" in
    up) gw=$(ip -4 route show default dev "$1" | awk '{print $3; exit}')
        ds=${DHCP4_DHCP_SERVER_IDENTIFIER:-}
        [ "$ds" != "$gw" ] || ds=""
        [ -n "$gw$ds" ] || exit 0
        # shellcheck disable=SC2086    # an empty one drops out
        ( /usr/local/sbin/pucknet join "$1" $gw $ds ) </dev/null >/dev/null 2>&1 & ;;
    down) ( /usr/local/sbin/pucknet down "$1" ) </dev/null >/dev/null 2>&1 & ;;
esac
EOF
    else
        log "no NetworkManager: pucknet won't join through the uplink by itself"
    fi
    put 644 "$PN_UNIT" <<'EOF'
[Unit]
Description=pucknet: let go of boxes not heard from in three minutes (the minute check)

[Service]
ExecStart=/usr/local/sbin/pucknet watch
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable -q pucknet-watch.service
    systemctl restart pucknet-watch.service      # the helper just placed may be new; watch keeps nothing
    log "pucknet: slot $ps, 10.102.0.$ps ($(awk '$1 == "slot" {print $4}' "$PN_DIR/peers"); a Pi hosts no box)"
}

pucknet_undo() {
    [ -f "$WG/pucknet.conf" ] || [ -d "$PN_DIR" ] || return 0
    target_wg_down pucknet
    systemctl disable -q --now pucknet-watch.service 2>/dev/null || true
    rm -rf "${PN_DIR:?}" /var/run/pucknet
    rm -f "$WG/pucknet.conf" "$PN_HELPER" "$PN_DISPATCHER" "$PN_UNIT"
    systemctl daemon-reload
    log "pucknet gone (its slot stays this box's: pucknet revoke retires it)"
}

target_undo() {
    pucknet_undo
    rm -f "$UNBOUND".conf "$UNBOUND"-*.conf /etc/sysctl.d/99-tunnel-puck.conf \
          /etc/systemd/system/wg-quick@.service.d/tunnel-puck-retry.conf "$DISPATCHER"
    systemctl restart unbound 2>/dev/null || true
    if [ "${1:-}" = all ]; then
        systemctl disable -q --now tunnel-puck-cloudflared.service 2>/dev/null || true
        rm -f /etc/systemd/system/tunnel-puck-cloudflared.service /etc/cloudflared/tunnel-puck.env
        log "cloudflared stopped: delete the tunnel and the Access application in the dashboard too"
    fi
    systemctl daemon-reload
}
