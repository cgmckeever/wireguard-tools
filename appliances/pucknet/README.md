# pucknet: the Link Between Your Boxes

Cable one of your boxes' WAN into another's LAN, and the two reach each other with no
setup: each box's own pages and SSH, and the devices on its LAN. On any other uplink, a
hotel's say, it stays all but silent ([What a Hotel Sees](#what-a-hotel-sees)). Every box
the tools manage has it: the OpenWrt routers (`wrt-ctl sync`), the OpenWrt pucks and the Pi
pucks (`tpk-ctl init`). A Pi puck only ever joins: it has no LAN to cable into.

Why it exists: plug one router's port into another's LAN with the port in `lan` mode (part
of that router's LAN), and the two LANs become one: a device on the first router's Wi-Fi can
take the second's address and leave through its tunnel, outside the first's kill switch.
Put the port in `wan` mode (its uplink) instead, and each router stays itself, but a
router's wan side refuses connections to it, so there's no LuCI or SSH from the other side.
pucknet is the way in for that case. (fruitsalad-tm cabled into mcnugget's LAN is the
example below.)

## Addresses

| Address | What it is |
|---|---|
| `10.102.0.<slot>` | the box itself: LuCI, SSH |
| `10.102.<slot>.x` | a device on its LAN: `x` is the device's last number in the /24 holding the box's own address (`192.168.1.50` on slot 3's LAN is `10.102.3.50`). A Pi puck has no LAN of its own, so none |

Each box has a **slot**, 1 to 254, given by the tools counting up the first time
pucknet is set up on it, and never given to another box
([NETWORKS.md](../../NETWORKS.md)). `tpk-ctl <puck> pucknet` and `wrt-ctl <router> pucknet`
(or `sync`) say it.

The tools use it too: when a box's usual address doesn't answer, `tpk-ctl` and `wrt-ctl`
try its pucknet address (after a puck's links, before its emergency door), and say so.
ssh keeps the box's key there as `pucknet-<box>`.

Reaching a box isn't logging in: LuCI still asks for the root password, and SSH for
your key. If this computer runs a full tunnel in the WireGuard app, `10.102.x` goes into
that tunnel, not to the box: turn it off (or exclude private addresses) first.

### Reaching the Boxes from This Computer

When this computer's only network is one of your boxes (its LAN or Wi-Fi), there's nothing
to do: `10.102.x` follows its default route to the box, and pucknet takes it from there.

When its internet comes from somewhere else (a hotel's Wi-Fi, with a cable to the box),
`10.102.x` follows the internet instead, and needs a route through the box.
`bin/pucknet` adds it:

```sh
bin/pucknet                   # pick the link, then for now or kept
bin/pucknet add mcnugget keep # the same without the list (a box's name, or a device: en8)
bin/pucknet status            # where 10.102.0.0/16 goes now, and what's kept
bin/pucknet remove            # take it away again
```

It lists this computer's links that have a router, and names the ones that are your
boxes (by `router.conf`'s `SSH` and `puck.conf`'s `SSH_LAN`, when those hold its address,
not a hostname) and the one that's the internet:

```
Through which link does 10.102.0.0/16 go?
  1) Wi-Fi (en0)   router 172.20.0.1   internet now
  2) USB 10/100/1000 LAN (en8)   router 192.168.100.1   mcnugget (your box)
```

- **For now:** a route until this computer restarts (`route add`).
- **Kept:** macOS's own route for that network service (`networksetup
  -setadditionalroutes`), back whenever that adapter is up, after a restart or a replug. The
  service's other routes stay (macOS sets them as one list, so it adds to them). On Linux,
  for now only: keep it in the network's own settings.

It shows each command before it runs it through `sudo`, which asks for your password. It
never changes a box.

## Setting It Up

There's nothing to do beyond the usual: `wrt-ctl <router> sync` sets it up on a router,
and `tpk-ctl <puck> init` on a puck. To bring it up to date alone: `wrt-ctl <router>
pucknet` or `tpk-ctl <puck> pucknet` (`tpk-ctl <puck> all` runs it too). A box that's both
has one, from either. A puck set up before pucknet existed needs that `pucknet` run once.

Run each box once; after that, a new box is known to the others already (each holds 8
spare slots' keys), so they need no run to reach it. Past 8 new boxes, run the others
again.

Then cable one box's WAN into another's LAN (on a one-port box, `port wan` first: see
[the router's README](../routers/openwrt/README.md)). The cable comes behind the box's Wi-Fi
(`port priority low`, the default), so the box keeps its own internet and the cable is only
the way through to the other box; `port priority high` makes the other box its internet.
When the cabled box's uplink comes up, it tries the other boxes at its new gateway, then at
the DHCP server that gave it its address (when that's another address), and the one there
answers. The tunnel-puck page shows that DHCP server, so you can see which box it is.

## Checking It

`wrt-ctl <router> status` and `tpk-ctl <puck> status` have a pucknet line, and the
box's pages (WireGuard Routing, Tunnel Puck) have a **pucknet** row saying the same: the
box's slot, then each box it's linked with, by name, and which way:

```
pucknet: slot 2 (10.102.0.2): mcnugget (10.102.0.1), the box this one is cabled into (eth0.1, 192.168.100.1), handshake 5s ago
pucknet: slot 1 (10.102.0.1): fruitsalad-tm (10.102.0.2), cabled into this one (192.168.100.218), handshake 40s ago
```

When the box it's cabled into also gave its uplink its address, the Tunnel Puck page's
**Uplink's DHCP server** row names it too (`192.168.100.1 — mcnugget (10.102.0.1), over
pucknet`). Names come with each box's pucknet run: a box on a spare slot shows as
`a box at 10.102.0.<slot>` until the others are run again.

The helper itself, on the box: `/usr/local/sbin/pucknet status` (as root) prints the slot
and switches, then a `PEER=` line per box heard from: its address, the seconds since its
handshake, where it is, its name, and the device this box joined it through (`-`: it
joined this box). Nothing listed after cabling: check the switches below, and that both
boxes have had their pucknet run.

## The Switches

Each box can turn off either side, kept with its slot (both on unless turned off):

| Command | Off means |
|---|---|
| `<tool> <box> pucknet join on\|off` | the box never joins through its uplink: not a packet when its uplink comes up |
| `<tool> <box> pucknet host on\|off` | boxes cabled into its LAN can't join it: the port is dropped on its LAN |

`<tool>` is `tpk-ctl` or `wrt-ctl`; the switch is the box's, whichever sets it. Each
applies the change to the box at once. A Pi puck has no LAN, so `host` means nothing
there.

## What a Hotel Sees

When a box's uplink comes up, it pings each peer it holds: the other boxes, and 8 spare
slots for boxes not made yet. Each ping goes out as a WireGuard handshake to the network's
gateway, then to its DHCP server if that's another address, with 5 seconds to answer
after each. Nobody there holds a box's key, so nothing answers, and the box lets every
peer go: a handshake or two per peer per address, then nothing. The port every box listens on (52100) never
answers a packet without a key, so it looks closed to anyone scanning.

A box that did join lets go when its uplink goes down, or after three minutes without a
handshake (a check every minute, by a quiet service that logs nothing each time), so
nothing is sent towards a box that's gone. When pucknet itself restarts (a run that changed
its settings, a boot), the box joins again through its uplinks by itself; a run that
changes nothing leaves it running, so a box joined now stays.

## The Secret

Every box's pucknet key is worked out from one secret, in `fleet/pucknet.json` on this
computer. It never goes to a box: each box gets only its own private key, the fleet's
PresharedKey and the others' public keys. **Back the file up**: without it, the tools
make a new secret, and every box needs `pucknet` run again. The slots are lost with it,
so the boxes may come back at different addresses.

| Command | What it does |
|---|---|
| `<tool> <box> pucknet revoke` | a lost box: its slot is retired for good, and each other box drops it at its next pucknet run |
| `<tool> <box> pucknet psk new` | a new fleet PresharedKey: a box not run since (a stolen one) can't reach the boxes that were |
| `<tool> <box> pucknet secret new` | every key new, the same way |

`psk new` and `secret new` are the fleet's, whichever box you name: they change only this
computer's file. Then run each box's pucknet (`wrt-ctl <router> pucknet`, `tpk-ctl <puck>
pucknet`), starting with any box you can reach only over pucknet, while you still can.

A lost box holds only its own key, so it can't pass for another box; revoking its slot
cuts it off once the others are run. Undoing a tool on a box keeps its slot.

## On the Box

| What | Where |
|---|---|
| the helper (join, let go, rejoin after a restart, the minute check and its loop, status) | `/usr/local/sbin/pucknet` (this folder's `pucknet`) |
| its key, the PresharedKey (mode 600), the peers | `/etc/pucknet/` (also in the interface's config, as for any WireGuard interface) |
| OpenWrt: the interface and its peers, the unreachable route for the rest of `10.102.0.0/16` | uci `network.pucknet`, `pucknet_<slot>`, `pucknet_none` |
| OpenWrt: its zone (input accepted, masqueraded from the LAN), the LAN's way in, the port | uci `firewall.pn_zone`, `pn_fwd_lan`, `pn_port_wan` (join), `pn_port_lan` (host): ACCEPT when on, DROP when off |
| OpenWrt: the LAN's map, and nothing else forwarded in | `/usr/share/nftables.d/chain-pre/dstnat/30-pucknet.nft`, `.../forward/30-pucknet.nft` |
| OpenWrt: the hook, the minute check (procd keeps `pucknet watch` running), the backup list | `/etc/hotplug.d/iface/95-pucknet`, `/etc/init.d/pucknet` (System > Startup), `/lib/upgrade/keep.d/pucknet` |
| OpenWrt with dropbear bound to one interface | uci `dropbear.pn` (SSH on pucknet too) |
| a wrt router: the LAN into pucknet with the kill switch on, and pucknet's addresses off the tunnels | uci `firewall.wr_pucknet_ok`, `network.wr_pucknet` (priority 2580) |
| a Pi: the interface (nothing forwarded to or from it) | `/etc/wireguard/pucknet.conf` (wg-quick) |
| a Pi: the hook, the minute check (`pucknet watch`) | `/etc/NetworkManager/dispatcher.d/91-pucknet`, `pucknet-watch.service` |

`undo` takes it all away when the box's last tool goes.

## What's Tested, and What Isn't

The tests run the helper and both setups against fakes: the keys (RFC 7748's vectors),
the slots, the config each box gets, the join and let-go logic, the lock, the switches
and undo. A real handshake over a cable, the firewall's packets and the hotel's silence
need two real boxes.
