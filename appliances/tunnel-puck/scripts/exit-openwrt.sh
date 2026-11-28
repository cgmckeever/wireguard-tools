# exit-openwrt.sh: tunnel-puck-exit's rules on OpenWrt: a table of tunnel-puck's own,
# inet tunnel_puck, beside fw4's (an fw4 reload leaves it alone). Its forward chain
# only drops what a mode forbids; fw4 accepts the rest (the tpk zone forwards to the
# uplink's) and does the NAT. bin/tpk-ctl puts this in at tunnel-puck-exit's @rules@ line.

NFT_TABLE="inet tunnel_puck"

# The table, its forward chain and the map from an interface to its own chain.
nft_base() {
    nft add table $NFT_TABLE
    nft add map $NFT_TABLE exits '{ type ifname : verdict; }'
    nft add chain $NFT_TABLE forward '{ type filter hook forward priority -5; policy accept; }'
    nft list chain $NFT_TABLE forward | grep -q 'vmap @exits' || nft add rule $NFT_TABLE forward iifname vmap @exits
    # Fail closed: tunnel-puck's interface with no chain of its own yet (between its ifup
    # and its exit's rules, or a failed up) forwards nothing. Each chain ends in accept,
    # so only those reach this.
    if ! nft list chain $NFT_TABLE forward | grep -q 'iifname "wgpk\*" drop'; then
        # Chains an older tunnel-puck-exit made don't end in accept: give them theirs first,
        # or their interfaces would fall through to the drop until they restart.
        for c in $(nft list table $NFT_TABLE | sed -n 's/^[[:space:]]*chain \(x_[^ ]*\) {.*/\1/p'); do
            nft list chain $NFT_TABLE "$c" | grep -qE '^[[:space:]]*accept$' || nft add rule $NFT_TABLE "$c" accept
        done
        nft add rule $NFT_TABLE forward iifname "wgpk*" drop
    fi
}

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
}

rules_down() {
    nft delete element $NFT_TABLE exits "{ $1 }" 2>/dev/null || true
    nft delete chain $NFT_TABLE "x_$1" 2>/dev/null || true
}
