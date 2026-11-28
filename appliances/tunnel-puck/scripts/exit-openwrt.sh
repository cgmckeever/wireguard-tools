# exit-openwrt.sh: tunnel-puck-exit's rules on OpenWrt: a table of tunnel-puck's own,
# inet tunnel_puck, beside fw4's (an fw4 reload leaves it alone). Its forward chain
# only drops what a mode forbids; fw4 accepts the rest (the tpk zone forwards to the
# uplink's) and does the NAT. bin/tpk-ctl puts this in at tunnel-puck-exit's @rules@ line.

NFT_TABLE="inet tunnel_puck"
EXIT_IFS="wgpke wgpka wgpkl"      # ids.sh's jumps' prefixes (egress, egress+lan, lan), each <prefix>_*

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
add chain $NFT_TABLE forward { type filter hook forward priority -5; policy accept; }
add rule $NFT_TABLE forward iifname vmap @exits
add rule $NFT_TABLE forward iifname "wgpk*" drop
add chain $NFT_TABLE input { type filter hook input priority -5; policy accept; }
add rule $NFT_TABLE input iifname vmap @inputs
$(for x in $EXIT_IFS; do echo "add rule $NFT_TABLE input iifname \"${x}_*\" drop"; done)
add chain $NFT_TABLE prerouting { type nat hook prerouting priority dstnat; policy accept; }
add rule $NFT_TABLE prerouting iifname vmap @lanmaps
EOF
        return 0
    fi
    nft add map $NFT_TABLE exits '{ type ifname : verdict; }'
    nft add map $NFT_TABLE inputs '{ type ifname : verdict; }'
    nft add map $NFT_TABLE lanmaps '{ type ifname : verdict; }'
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
}

rules_base() { nft_base; }

# rules_up <interface> <uplink> <mode> <LAN or ->: that interface's chain, made afresh in
# one transaction (nft -f), so a chain already in use never stands empty; then the map's
# element for it (the same each time: adding it again is no error).
rules_up() {
    nft_base
    c="x_$1"
    nft add chain $NFT_TABLE "$c"
    {
        echo "flush chain $NFT_TABLE $c"
        [ "$4" = - ] || echo "add rule $NFT_TABLE $c oifname \"$2\" ip daddr $4 accept"
        if [ "$3" = lan ]; then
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
}

rules_down() {
    nft delete element $NFT_TABLE inputs "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "i_$1" 2>/dev/null || true
    nft delete element $NFT_TABLE lanmaps "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "m_$1" 2>/dev/null || true
    nft delete element $NFT_TABLE exits "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "x_$1" 2>/dev/null || true
}
