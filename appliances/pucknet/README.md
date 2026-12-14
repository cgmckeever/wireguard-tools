# pucknet: the Link Between Your Boxes

Cable one of your boxes' WAN into another's LAN, and the two reach each other with no
setup: each box's own pages and SSH, and the devices on its LAN. On any other uplink, a
hotel's say, it stays silent. Every box the tools manage has it: the OpenWrt routers
(`wrt-ctl`), the OpenWrt pucks and the Pi pucks (`tpk-ctl`).

Why it exists: plug fruitsalad-tm's port into mcnugget's LAN with the port in `lan`
mode and the two LANs become one (a device on fruit's Wi-Fi can take mcnugget's lease
and leave through mcnugget's tunnel, outside fruit's kill switch). With the port in
`wan` mode fruit stays itself, but its wan zone refuses connections to the router, so
there's no LuCI or SSH from mcnugget's side. pucknet is the way in for the second case.

## Addresses

| Address | What it is |
|---|---|
| `10.102.0.<slot>` | the box itself: LuCI, SSH |
| `10.102.<slot>.x` | a device on its LAN: `x` is the device's last number in the /24 holding the box's own address (`192.168.1.50` on slot 3's LAN is `10.102.3.50`). A Pi puck has no LAN of its own, so none |

Each box has a **slot**, 1 to 254, given by the tools counting up the first time
pucknet is set up on it, and never given to another box
([NETWORKS.md](../../NETWORKS.md)). `tpk-ctl <box> pucknet` and `wrt-ctl <router> sync`
say it.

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
`bin/pucknet-route` adds it:

```sh
bin/pucknet-route                    # pick the link, then for now or kept
bin/pucknet-route add mcnugget keep  # the same without the list (a box's name, or a device: en8)
bin/pucknet-route status             # where 10.102.0.0/16 goes now, and what's kept
bin/pucknet-route remove             # take it away again
```

It lists this computer's links that have a router, and names the ones that are your
boxes (by `router.conf`'s `SSH` and `puck.conf`'s `SSH_LAN`) and the one that's the internet:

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
and `tpk-ctl <puck> pucknet` (or `all`) on a puck. A box that's both has one, from
either. Run each box once; after that, a new box is known to the others already (each
holds 8 spare slots' keys), so they need no sync to reach it.

Then cable one box's WAN into another's LAN (on a one-port box, `port wan` first: see
[the router's README](../routers/openwrt/README.md)). The cable comes behind the box's Wi-Fi
(`port priority low`, the default), so the box keeps its own internet and the cable is only
the way through to the other box; `port priority high` makes the other box its internet. When the cabled box's uplink comes
up, it tries the other boxes through its new gateway, and the one there answers.

## The Switches

Each box can turn off either side, kept with its slot (both on unless turned off):

| Command | Off means |
|---|---|
| `<tool> <box> pucknet join on\|off` | the box never joins through its uplink: not a packet when its uplink comes up |
| `<tool> <box> pucknet host on\|off` | boxes cabled into its LAN can't join it: the port stays shut on its LAN |

`<tool>` is `tpk-ctl` or `wrt-ctl`; the switch is the box's, whichever sets it. Each
applies the change to the box at once.

## What a Hotel Sees

When a box's uplink comes up, it sends one ping to each other box's address, which goes
out as a WireGuard handshake to the network's gateway, and waits 5 seconds. Nobody there
holds a box's key, so nothing answers, and the box lets every peer go: about two
handshake packets per box, then nothing. The port every box listens on (52100) never
answers a packet without a key, so it looks closed to anyone scanning.

A box that did join lets go when its uplink goes down, or after three minutes without a
handshake (a check every minute, by a quiet service that logs nothing each time), so
nothing is sent towards a box that's gone.

## The Secret

Every box's pucknet key is worked out from one secret, in `fleet/pucknet.json` on this
computer. It never goes to a box: each box gets only its own private key, the fleet's
PresharedKey and the others' public keys. **Back the file up**: without it, the tools
make a new secret, and every box needs `pucknet` run again.

| Command | What it does |
|---|---|
| `<tool> <box> pucknet revoke` | a lost box: its slot is retired for good, and each other box drops it at its next pucknet run |
| `<tool> <box> pucknet psk new` | a new fleet PresharedKey: a box not run since (a stolen one) can't reach the boxes that were |
| `<tool> <box> pucknet secret new` | every key new, the same way |

A lost box holds only its own key, so it can't pass for another box; revoking its slot
cuts it off once the others are run. Undoing a tool on a box keeps its slot.

## On the Box

| What | Where |
|---|---|
| the helper (join, let go, the minute check and its loop, status) | `/usr/local/sbin/pucknet` (this folder's `pucknet`) |
| its key, the PresharedKey (mode 600), the peers | `/etc/pucknet/` |
| OpenWrt: the interface and its peers, the unreachable route for the rest of `10.102.0.0/16` | uci `network.pucknet`, `pucknet_<slot>`, `pucknet_none` |
| OpenWrt: its zone (input accepted, masqueraded from the LAN), the LAN's way in, the port | uci `firewall.pn_zone`, `pn_fwd_lan`, `pn_port_wan` (join on), `pn_port_lan` (host on) |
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
