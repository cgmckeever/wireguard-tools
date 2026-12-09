# exit-debian.sh: tunnel-puck-exit's rules on Debian and Raspberry Pi OS: iptables.
# bin/tpk-ctl puts this in at tunnel-puck-exit's @rules@ line.

# own_lan_dev: nothing: a Pi puck has no LAN of its own (it's a guest on the friend's),
# so a puck-LAN jump reaches nothing on it (tunnel-puck-exit says so).
own_lan_dev() { :; }
dns_here_ok() { false; }         # no resolver of the puck's own for its jumps: DNS goes out as asked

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

# rules_base: nothing on Debian: an exit that fails makes wg-quick take its interface
# down (a PostUp that fails stops it), so there's nothing to forward from in the meantime.
rules_base() { :; }

# input_rules <interface> <own address or ->: what reaches the puck itself on it, as
# "-I <rule>" lines (inserted in this order, so the last is first): everything else
# dropped; replies; on the link, what's addressed to its own IP.
input_rules() {
    echo "-I INPUT -i $1 -j DROP"
    [ "$2" = - ] || echo "-I INPUT -i $1 -d $2 -j ACCEPT"
    echo "-I INPUT -i $1 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"
}

rules_up() {
    input_rules "$1" "$7" | while read -r op rule; do
        # shellcheck disable=SC2086
        ensure filter "$op" $rule
    done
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
    input_rules "$1" "$7" | while read -r op rule; do
        # shellcheck disable=SC2086
        iptables -D $rule 2>/dev/null || true      # not there (an exit from before they were): fine
    done
    [ "$5" = - ] || [ "$6" = - ] || iptables -t nat -D PREROUTING -i "$1" -d "$5" -j NETMAP --to "$6" || true
    [ "$4" = - ] || iptables -D FORWARD -i "$1" -o "$2" -d "$4" -j ACCEPT || true
    forward_rules "$1" "$2" "$3" | while read -r op rule; do
        # shellcheck disable=SC2086
        iptables -D $rule || true
    done
    # The uplink's NAT goes with the last exit on it: no other exit's state names that uplink.
    for f in "$STATE".*; do
        case "$f" in "$STATE.$1"|"$STATE.lock") continue ;; esac
        [ -r "$f" ] || continue
        read -r other _ < "$f" || true
        [ "$other" != "$2" ] || return 0
    done
    iptables -t nat -D POSTROUTING -o "$2" -j MASQUERADE 2>/dev/null || true
}
