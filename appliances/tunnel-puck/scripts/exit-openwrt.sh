# exit-openwrt.sh: tunnel-puck-exit's rules on OpenWrt: a table of tunnel-puck's own,
# inet tunnel_puck, beside fw4's (an fw4 reload leaves it alone). Its forward chain
# only drops what a mode forbids; fw4 accepts the rest (the tpk zone forwards to the
# uplink's) and does the NAT. bin/tpk-ctl puts this in at tunnel-puck-exit's @rules@ line.

NFT_TABLE="inet tunnel_puck"
EXIT_IFS="wgpke wgpka wgpkl wgpkp"      # ids.sh's jumps' prefixes (egress, egress+lan, lan, puck), each <prefix>_*
# The puck-LAN jumps' replies: a router (wrt) sends what comes from its LAN into its own
# tunnel (an ip rule on iif br-lan), and a reply to the jump's peer (10.98.n.14) must go
# back over the jump instead. This rule, ahead of wrt's (2599 and up), sends anything to
# tunnel-puck's jump range by the main table's own routes (each jump's /30), never its
# default route; it stands while any puck exit is up.
PUCK_RULE="to 10.98.0.0/16 lookup main suppress_prefixlength 0 pref 2590"

# dns_puck_ok: Puck DNS can be on: the router's own resolver (dnsmasq) answers the jumps' DNS.
dns_puck_ok() { true; }

# own_lan_dev: the device of the router's lan network (br-lan), the puck's own LAN.
own_lan_dev() { ubus call network.interface.lan status 2>/dev/null | jsonfilter -e '@.l3_device' 2>/dev/null || true; }

# The table: a forward chain that sends each interface to its own chain (the exits map),
# and drops anything from a wgpk* interface that has none yet; an input chain sending each
# exit's interface to its own chain, for what reaches the puck itself (the inputs map; a
# wgt-routing link has no exit, and its peer is the gateway alone), and dropping anything
# from an exit's interface that has none yet; and the LAN maps' prerouting chain.
# The input drop names the exits' prefixes (EXIT_IFS, each <prefix>_*), not wgpk*: the link, wgpk_<gateway>,
# has no inputs element, and tpk-ctl reaches the puck over it.
# Made in one transaction (nft -f), the drop in it from the start, so it never stands
# without it; each piece is checked again after (a table from an older tunnel-puck-exit).
nft_base() {
    if ! nft list table $NFT_TABLE >/dev/null 2>&1; then
        nft -f - <<EOF
add table $NFT_TABLE
add map $NFT_TABLE exits { type ifname : verdict; }
add map $NFT_TABLE inputs { type ifname : verdict; }
add map $NFT_TABLE lanmaps { type ifname : verdict; }
add map $NFT_TABLE dnsmaps { type ifname : verdict; }
add chain $NFT_TABLE forward { type filter hook forward priority -5; policy accept; }
add rule $NFT_TABLE forward iifname vmap @exits
add rule $NFT_TABLE forward iifname "wgpk*" drop
add chain $NFT_TABLE input { type filter hook input priority -5; policy accept; }
add rule $NFT_TABLE input iifname vmap @inputs
$(for x in $EXIT_IFS; do echo "add rule $NFT_TABLE input iifname \"${x}_*\" drop"; done)
add chain $NFT_TABLE prerouting { type nat hook prerouting priority dstnat; policy accept; }
add rule $NFT_TABLE prerouting iifname vmap @lanmaps
add rule $NFT_TABLE prerouting iifname vmap @dnsmaps
EOF
        return 0
    fi
    nft add map $NFT_TABLE exits '{ type ifname : verdict; }'
    nft add map $NFT_TABLE inputs '{ type ifname : verdict; }'
    nft add map $NFT_TABLE lanmaps '{ type ifname : verdict; }'
    nft add map $NFT_TABLE dnsmaps '{ type ifname : verdict; }'
    nft add chain $NFT_TABLE forward '{ type filter hook forward priority -5; policy accept; }'
    nft list chain $NFT_TABLE forward | grep -q 'vmap @exits' || nft add rule $NFT_TABLE forward iifname vmap @exits
    nft list chain $NFT_TABLE forward | grep -q 'iifname "wgpk\*" drop' || nft add rule $NFT_TABLE forward iifname "wgpk*" drop
    nft add chain $NFT_TABLE input '{ type filter hook input priority -5; policy accept; }'
    nft list chain $NFT_TABLE input | grep -q 'vmap @inputs' || nft add rule $NFT_TABLE input iifname vmap @inputs
    for x in $EXIT_IFS; do
        nft list chain $NFT_TABLE input | grep -qF "iifname \"${x}_*\" drop" || nft add rule $NFT_TABLE input iifname "${x}_*" drop
    done
    nft add chain $NFT_TABLE prerouting '{ type nat hook prerouting priority dstnat; policy accept; }'
    nft list chain $NFT_TABLE prerouting | grep -q 'vmap @lanmaps' || nft add rule $NFT_TABLE prerouting iifname vmap @lanmaps
    nft list chain $NFT_TABLE prerouting | grep -q 'vmap @dnsmaps' || nft add rule $NFT_TABLE prerouting iifname vmap @dnsmaps
}

rules_base() { nft_base; }

# rules_up <interface> <way out> <mode> <LAN or ->: that interface's chain, made afresh in
# one transaction (nft -f), so a chain already in use never stands empty; then the map's
# element for it (the same each time: adding it again is no error).
rules_up() {
    nft_base
    c="x_$1"
    nft add chain $NFT_TABLE "$c"
    {
        echo "flush chain $NFT_TABLE $c"
        # Puck DNS on: what's forwarded to port 53 is a lookup that began before it (conntrack
        # keeps a flow's first way: new ones are redirected above). Rejected, the device asks
        # again at once, from a new port, and that one is redirected.
        [ "${8:--}" != on ] || echo "add rule $NFT_TABLE $c meta l4proto { tcp, udp } th dport 53 reject"
        [ "$4" = - ] || echo "add rule $NFT_TABLE $c oifname \"$2\" ip daddr $4 accept"
        if [ "$3" = lan ] || [ "$3" = puck ]; then
            echo "add rule $NFT_TABLE $c drop"
        else
            echo "add rule $NFT_TABLE $c ip daddr { $PRIVATE } drop"
            echo "add rule $NFT_TABLE $c oifname != \"$2\" drop"
            echo "add rule $NFT_TABLE $c accept"         # past the forward chain's fail-closed drop
        fi
    } | nft -f -
    nft add element $NFT_TABLE exits "{ $1 : jump $c }"
    # What reaches the puck itself on it: replies; on the link, what's addressed to its own IP.
    i="i_$1"
    nft add chain $NFT_TABLE "$i"
    {
        echo "flush chain $NFT_TABLE $i"
        echo "add rule $NFT_TABLE $i ct state established,related accept"
        [ "$7" = - ] || echo "add rule $NFT_TABLE $i ip daddr $7 accept"
        # The redirected DNS; off too, for lookups redirected before it went off (as above).
        [ "${8:--}" = - ] || echo "add rule $NFT_TABLE $i meta l4proto { tcp, udp } th dport 53 accept"
        echo "add rule $NFT_TABLE $i drop"
    } | nft -f -
    nft add element $NFT_TABLE inputs "{ $1 : jump $i }"
    # The LAN as the gateway reaches it: <map> one to one onto the LAN's /24, before
    # routing (the forward chain then sees the LAN); conntrack turns the replies back.
    m="m_$1"
    if [ "$5" != - ] && [ "$6" != - ]; then
        nft add chain $NFT_TABLE "$m"
        printf 'flush chain %s %s\nadd rule %s %s ip daddr %s dnat ip prefix to %s\n' \
            "$NFT_TABLE" "$m" "$NFT_TABLE" "$m" "$5" "$6" | nft -f -
        nft add element $NFT_TABLE lanmaps "{ $1 : jump $m }"
    else
        nft delete element $NFT_TABLE lanmaps "{ $1 }" 2>/dev/null || true
        nft delete chain $NFT_TABLE "$m" 2>/dev/null || true
    fi
    # Puck DNS on: port 53, whoever it was for, to the router's own
    # resolver (redirect: to this interface's address, which the input above lets in).
    d="d_$1"
    if [ "${8:--}" = on ]; then
        nft add chain $NFT_TABLE "$d"
        printf 'flush chain %s %s\nadd rule %s %s meta l4proto { tcp, udp } th dport 53 redirect to :53\n' \
            "$NFT_TABLE" "$d" "$NFT_TABLE" "$d" | nft -f -
        nft add element $NFT_TABLE dnsmaps "{ $1 : jump $d }"
    else
        nft delete element $NFT_TABLE dnsmaps "{ $1 }" 2>/dev/null || true
        nft delete chain $NFT_TABLE "$d" 2>/dev/null || true
    fi
    # shellcheck disable=SC2086
    [ "$3" != puck ] || ip rule show pref 2590 | grep -q . || ip rule add $PUCK_RULE
}

rules_down() {
    nft delete element $NFT_TABLE dnsmaps "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "d_$1" 2>/dev/null || true
    nft delete element $NFT_TABLE inputs "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "i_$1" 2>/dev/null || true
    nft delete element $NFT_TABLE lanmaps "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "m_$1" 2>/dev/null || true
    nft delete element $NFT_TABLE exits "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "x_$1" 2>/dev/null || true
    # The puck-LAN rule goes with the last puck exit: no other exit's state is in mode puck.
    [ "$3" = puck ] || return 0
    for f in "$STATE".*; do
        case "$f" in "$STATE.$1"|"$STATE.lock") continue ;; esac
        [ -r "$f" ] || continue
        read -r _ _ other _ < "$f" || true
        [ "$other" != puck ] || return 0
    done
    # shellcheck disable=SC2086
    ip rule del $PUCK_RULE 2>/dev/null || true
}
