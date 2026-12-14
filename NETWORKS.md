# Networks

Every address range wireguard-tools uses, in one place. They're all private
(RFC 1918 and IPv6 ULA), chosen to stay clear of each other and of common home
and office LANs. The LANs the boxes join (a home's `192.168.1.0/24`, a hotel's)
aren't the tools': they're listed only where something maps onto them.

## At a Glance

| Range | What it is | Where | Set by |
|---|---|---|---|
| `WG_SUBNET` (a /24 unless `--subnet` sets /16–/30) | a server's clients' tunnel addresses | each server's `wg0`, the server `.1` | `wgt setup`: random in `10.200–255.x.0/24`, or `--subnet` |
| `WG_SUBNET6`, a /64 | the same for IPv6 | each server's `wg0` | `wgt setup`: random in `fd00::/8`, or `--subnet6` |
| `10.9.0.0/16`, a /24 per server: `10.9.S.0/24` | the devices' static addresses: server S's device network, one number per device, the same on every server | server S's `wg0` too, the server `10.9.S.1` | wgt (`DEVICE_NETS`; S is the server's number, `SERVER_NUMBER`) |
| `10.98.n.0/28` | a tunnel-puck link's jumps (the reverse tunnels `wgt` reaches the puck through) | the gateway and the puck | tunnel-puck (`ids.sh`: `JUMP_NET`) |
| `10.99.0.0/24`, a /30 per link | tunnel-puck's links, puck to gateway | the gateway (`wgpk_<puck>`) and the puck (`wgpk_<gateway>`) | tunnel-puck (`TPK_LINK`) |
| `10.100.n.0/24` | a puck's LAN, as clients reach it through its LAN jumps | routed on the gateway, mapped on the puck onto its LAN | tunnel-puck (`ids.sh`: `LAN_MAP`) |
| `10.101.n.0/24` (or `JUMP_PUCKLAN_MAP`) | a puck's own LAN (an OpenWrt puck that's a router), as clients reach it through its puck-LAN jump | routed on the gateway, mapped on the puck onto its own LAN | tunnel-puck (`ids.sh`: `PUCK_MAP`) |
| `10.102.0.<slot>/32` | pucknet: a box's own address on the dormant link between the boxes | every managed box (`pucknet`) | wrt-ctl/tpk-ctl (`PUCKNET_NET`; the slot from `fleet/pucknet.json`) |
| `10.102.<slot>.0/24` | pucknet: a box's LAN as the other boxes reach it (the /24 holding the box's own address; none for a Pi puck) | mapped on that box onto its LAN | wrt-ctl/tpk-ctl |
| `172.16.0.2/32` (and an IPv6 /128) | a WARP interface's own address | each `warp` and `wx-<code>` | Cloudflare |
| a jump provider's addresses (Proton's `10.2.0.2/32`, ...) | a jump tunnel's own address | each `px-<code>` | the provider (its config) |

n is a link's number, from its `TPK_LINK`: the n-th /30 in `10.99.0.0/24`, 0 to 63.
`10.98.n`, `10.99.0`, `10.100.n` and `10.101.n` all follow it, so one link's ranges line up.
`JUMP_PUCKLAN_MAP` replaces a link's `10.101.n` with a private /24 of your choosing
(`192.168.101.0/24`), checked to stay clear of the ranges here (`10.101` included: it
would be another link's); two pucks on one gateway can't share one.

## On a Server (wgt)

- **`WG_SUBNET`** (`--subnet`, saved in `wg-tools.state`): `wg0`'s IPv4 network.
  The server is `.1`; each config gets the next free address. Picked at random
  in `10.200–255.x.0/24`, away from home and office LANs, and from routes the
  host already has. Setup refuses one that overlaps a route the host has, the
  devices' network, a jump's routes, or tunnel-puck's ranges below.
- **`WG_SUBNET6`** (`--subnet6`): the IPv6 twin, a random ULA /64 (`fd..`).
- **`10.9.S.0/24`, server S's device network.** Each server has a number S,
  1 to 254 (`SERVER_NUMBER` in `wg-tools.state`; wgt-ctl keeps them in
  `fleet/server-list.json`, counting up from 1 and never giving one twice; wgt
  alone suggests 254, counting down). Each device gets one number, the same on
  every server (`fleet/device-list.json`): `10.9.S.<number>` reaches that device
  through whichever of its configs on server S is in use, and server S itself is
  `10.9.S.1`. A device is `10.9.1.12` on server 1 and `10.9.2.12` on server 2, so
  the address says which server it goes through. A server with no number has no
  static addresses; one set up before numbers keeps `10.9.8.0/24` until it's given
  one. The whole `10.9.0.0/16` is kept clear, as a number can change. See
  [Static device addresses](README.md#static-device-addresses).
- **WARP:** the server's `warp` interface, and each jump's `wx-<code>`, use the
  address Cloudflare gives (`172.16.0.2/32`).
- **Jumps:** a jump tunnel `px-<code>` has the address in its provider's config.
  A routes-only jump's routes (`wgt jump routes`) are what it sends into the jump;
  a tunnel-puck LAN-only jump's are its `10.100.n.0/24`, a puck-LAN jump's its
  `10.101.n.0/24` or `JUMP_PUCKLAN_MAP` (below).

## tunnel-puck (a puck and its gateways)

One set per link (puck to gateway), from the link's number n
([Fixed Values](appliances/tunnel-puck/README.md#fixed-values)):

| Range | puck1 on bossk (n = 0) | What it is |
|---|---|---|
| `10.99.0.(4n)/30`: gateway `+1`, puck `+2` | `10.99.0.0/30`: bossk `10.99.0.1`, puck1 `10.99.0.2` | the link |
| `10.98.n.0/28`: main jump `.1/.2`, LAN jump `.5/.6`, LAN-only jump `.9/.10`, puck-LAN jump `.13/.14` | `10.98.0.x` | the jumps over the link (`wgt` routing) |
| `10.100.n.0/24` | `10.100.0.0/24` | the puck's LAN through its LAN jumps |
| `10.101.n.0/24`, or `JUMP_PUCKLAN_MAP` | `10.101.0.0/24` | the puck's own LAN through its puck-LAN jump |

**The LAN map.** The gateway's routes into a LAN-only jump are always the link's
`10.100.n.0/24`. On the puck, `tunnel-puck-exit` maps that range one to one onto
the /24 of the LAN it's on (`NETMAP` on a Pi, nftables' `dnat ip prefix to` on
OpenWrt), and remaps it when the puck's network changes. So the friend's
`192.168.1.50` is `10.100.n.50` to your devices, wherever the puck is plugged in,
and two pucks on LANs with the same addresses don't clash. A LAN bigger than a /24
is reached for the /24 the puck is in. `tpk-ctl status` and `tpk-ctl test` show
the mapping.

**The puck's own LAN.** An OpenWrt puck that's also a router has a LAN of its own,
behind it (its `lan` network). Its puck-LAN jump's routes are the link's
`10.101.n.0/24`, or the gateway file's `JUMP_PUCKLAN_MAP` (a private /24 you pick, like
`192.168.101.0/24`), mapped the same way onto that LAN's /24. Pick one that none of the
devices using it has as its own LAN.

## On an OpenWrt Router (wrt)

wrt has no ranges of its own. A router's tunnels use the client addresses their
servers give them (from that server's `WG_SUBNET`, and its `10.9.S.x`); table `2600`
and its rules are routing, not addresses. The router's LAN is its own. On a router
that's a puck too, tunnel-puck's rule at priority `2590` (to `10.98.0.0/16`) sends
replies to its jumps back over them, ahead of wrt's. wrt's rule at priority `2580` (to
`10.102.0.0/16`, the main table) keeps pucknet's addresses off the tunnels, ahead of both.

## pucknet (between the boxes)

Every managed box (an OpenWrt router or puck, a Pi puck) has a slot, 1 to 254, given by
the tools counting up and never given twice (`fleet/pucknet.json`). Cable one box's WAN
into another's LAN, and they reach each other over `pucknet`:

- **`10.102.0.<slot>`** is the box itself (SSH, LuCI).
- **`10.102.<slot>.x`** is a device on its LAN, mapped one to one onto the /24 of its LAN
  that holds the box's own address (`192.168.1.50` on slot 3's LAN is `10.102.3.50`). A
  Pi puck has no LAN of its own, so no map.

## Keeping Them Apart

- wgt refuses a `WG_SUBNET` that overlaps `10.9.0.0/16` (every server's device network), tunnel-puck's ranges
  (`10.98.0.0/16`, `10.99.0.0/24`, `10.100.0.0/16`, `10.101.0.0/16`: `TPK_NETS`), pucknet's
  `10.102.0.0/16` (`PUCKNET_NET`), a jump's routes, or a route the host already has.
- `tpk-ctl`/`wrt-ctl lan` refuses a box LAN that overlaps the devices' networks (`10.9.0.0/16`),
  tunnel-puck's ranges, pucknet's, a puck's `JUMP_PUCKLAN_MAP`, or the box's uplink network.
- `wgt jump routes` refuses routes that overlap the server's own subnet or the
  devices' networks (`10.9.0.0/16`).
- tunnel-puck refuses a `JUMP_PUCKLAN_MAP` anywhere in the ranges above (pucknet's included), or
  outside the private ranges.
- A new range goes here first, and in the code that owns it (wgt's `const.py`,
  tunnel-puck's `ids.sh`), with a check that keeps it clear of the others.
