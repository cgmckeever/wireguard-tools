# exit-debian.sh: tunnel-puck-exit's rules on Debian and Raspberry Pi OS: iptables.
# bin/tpk-ctl puts this in at tunnel-puck-exit's @rules@ line.

# ensure <table> <-I|-A> <rule...>: add the rule unless it's there already.
ensure() { t="$1" op="$2"; shift 2; iptables -t "$t" -C "$@" 2>/dev/null || iptables -t "$t" "$op" "$@"; }

# The rules up adds for <interface> <uplink> <mode>, as "-I|-A <rule>" lines (the LAN
# one apart). lan: everything from <interface> dropped, but for the LAN's rule above it.
forward_rules() {
    if [ "$3" = lan ]; then
        echo "-I FORWARD -i $1 -j DROP"
    else
        echo "-I FORWARD -i $1 -d $PRIVATE -j DROP"
        echo "-A FORWARD -i $1 -o $2 -j ACCEPT"
    fi
    echo "-A FORWARD -i $2 -o $1 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"
}

rules_up() {
    forward_rules "$1" "$2" "$3" | while read -r op rule; do
        # shellcheck disable=SC2086
        ensure filter "$op" $rule
    done
    [ "$4" = - ] || ensure filter -I FORWARD -i "$1" -o "$2" -d "$4" -j ACCEPT    # above the DROP
    ensure nat -A POSTROUTING -o "$2" -j MASQUERADE
    # The LAN as the gateway reaches it: <map> one to one onto the LAN's /24 (conntrack
    # turns the replies back), before routing, so the FORWARD rule above sees the LAN.
    [ "$5" = - ] || [ "$6" = - ] || ensure nat -A PREROUTING -i "$1" -d "$5" -j NETMAP --to "$6"
}

rules_down() {
    [ "$5" = - ] || [ "$6" = - ] || iptables -t nat -D PREROUTING -i "$1" -d "$5" -j NETMAP --to "$6" || true
    [ "$4" = - ] || iptables -D FORWARD -i "$1" -o "$2" -d "$4" -j ACCEPT || true
    forward_rules "$1" "$2" "$3" | while read -r op rule; do
        # shellcheck disable=SC2086
        iptables -D $rule || true
    done
}
