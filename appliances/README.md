# Appliances

An **appliance** is a box you own and place somewhere, set up once and left
running: a Raspberry Pi, or a small OpenWrt router. wireguard-tools gives one two
roles, and a box can have either or both:

| Role | What the box does | Tool | Its docs |
|---|---|---|---|
| **puck** | sits on a friend's home network, so a server's clients can exit from that home (or reach its LAN) | `bin/tpk-ctl` | [tunnel-puck/](tunnel-puck/README.md) |
| **router** | sends its own LAN through one of its WireGuard configs at a time, with a kill switch | `bin/wrt-ctl` | [routers/openwrt/](routers/openwrt/README.md) |

A Pi can be a puck. An OpenWrt router can be a puck, a router, or both (a GL.iNet
GL-AR300M16 is tested as both: [A Router That's Also a Tunnel
Puck](routers/openwrt/README.md#a-router-thats-also-a-tunnel-puck)). The tools work out
what a box runs by asking it (OpenWrt or Debian); nothing in the settings says so.

## Day to Day

From the repository's top, by role (each tool's README has more):

- **A puck:** `bin/tpk-ctl <puck> status` (at a glance), `test` (PASS/FAIL), `client
  <device>` (a config through it), `disable`/`enable` ([tunnel-puck](tunnel-puck/README.md#day-to-day)).
- **A router:** `bin/wrt-ctl <router> status`, `use <tunnel>`, `killswitch on|off`,
  `sync` ([openwrt](routers/openwrt/README.md#day-to-day)).
- **Its Wi-Fi, either role:** edit `wifi.conf` (what it joins) or `ap.conf` (what it
  broadcasts, OpenWrt) below, then `wifi sync` or `ap sync` with either tool.
- **What's on it:** `check` with either tool (reads only), which also notes the box in
  the box's `README.md` in the store (below).

## In the Store

Each box has one folder in `~/wg-tunnels/fleet/appliances/` (`$WG_CONFIG_HOME/fleet/appliances/` when set),
named for it, and a folder in it for each role it has:

```
fleet/appliances/glmini1/
  README.md            your notes, and a block the tools keep (below)
  wifi.conf            the Wi-Fi it joins: one list, whatever its roles
  ap.conf              OpenWrt: the Wi-Fi it broadcasts (its access points)
  puck/                it's a puck: puck.conf, gateways/<gateway>.conf (tpk-ctl)
  router/              it's a router: router.conf, backups/ (wrt-ctl)
  log/                 wrt-ctl log: the box's log as fetched, the newest LOG_KEEP
```

- **What the tools note in `README.md`:** `check` writes what the box is (model, OS, ports,
  roles). `init` writes the day it was `Set up`, once. `Router code` (`wrt-ctl`'s `sync`,
  `add`, `remove`) and `Puck code` (`tpk-ctl`'s `update`, `link`, `all`) say when that role's code
  last went on it from this computer, and from which commit of this repo (`+ edits`: with
  changes not committed), so you can tell a box is behind while it's offline. One line per role:
  updating one doesn't update the other. `undo` takes its line away.
- **One name per box:** the folder's name is the puck's name for `tpk-ctl` and the
  device's name for `wrt-ctl` (its tunnels are `devices/<name>/config/`). A puck's name
  on its links is 10 characters at most (its interfaces' names hold it): a box with a
  longer name goes by a shorter one there, `PUCK_NAME` in `puck/puck.conf`, which `tpk-ctl`
  asks for once (Enter takes the first 10 characters).
- **One Wi-Fi list:** `wifi.conf` (`name::password` lines, most preferred first; an
  empty password is an open network; the example is [wifi.conf.example](wifi.conf.example)).
  Either tool's `wifi sync` turns it into the box's Wi-Fi, to the same result: on
  OpenWrt, Travelmate's list of uplinks, named the same whichever tool ran; on a Pi,
  NetworkManager's saved networks.
  - **Only the list is joined:** on OpenWrt, a station the router already has for a
    listed network is used as it is; Travelmate's own entries for anything else are
    switched off while the list is in charge (how each was is noted in
    `/etc/owrt/`), and `wifi remove all` puts them back. Whenever the router has stations
    of its own (until a `wifi edit` sync removes them), `wifi sync`, `add` and `on`/`off`
    name them and ask first
    (`WRT_YES=1`/`TPK_YES=1`: yes). A `wifi edit` sync is different: the router's own
    entries go, notes too (the ones you kept are in `wifi.conf` now), so after one there's
    nothing for `wifi remove all` to put back.
  - **Refused:** a list with no networks (an unedited example would take every network
    off the box: `wifi remove all` is how to mean that), and `wifi remove` of the
    network that's the uplink right now (`all` too: plug in ethernet first; a sync that
    drops it keeps it until it's off it). The examples'
    sample lines with a published password are refused too.
  - **Never given up on (OpenWrt):** Travelmate switches a network off for good after 3
    failed joins in a row (a few bad minutes of a hotel's Wi-Fi). The box switches one the
    list has on back on, within 10 minutes. So keep a network off with `wifi off`, not in LuCI.
  - **Off, kept:** a line starting with `!` (`!hotel::password`) is saved on the box but
    never joined: Travelmate's entry for it is off (a Pi: autoconnect off). `wifi off
    <name>` and `wifi on <name>` add or take away the mark in `wifi.conf`, then sync.
    A network whose name starts with `!` can't be listed. One that's the uplink when it's
    marked off stays connected: a Pi until that drops; an OpenWrt box leaves it on (said)
    until a sync while it isn't the uplink.
  - **`wifi edit`** shows `wifi.conf`'s networks at the terminal, numbered, in the order
    they're tried: each one enabled or disabled in `wifi.conf`; enabled, disabled or not
    configured on the box now (and connected, for the uplink); and what a sync does there
    (add it, remove it, enable it, disable it, new password; blank when it matches; when
    only the order differs, a line under the list says so). Any the box has that `wifi.conf`
    doesn't (a router's own, saved in LuCI, the uplink maybe) follow as "not listed": a sync
    removes them (the uplink once the box is off it), unless you pick one and keep it (it
    joins `wifi.conf` with its password, as the box has it; one the list's rules refuse, a
    key under 8 characters or a name starting with `#` or `!`, holding `::` or with a space
    at either end, stays off it, said). A network's number: enable or disable it, remove it, a new password, or use the
    router's setting; then a) add (a name already listed gets the new password, enabled),
    r) start over from the box's list (shown when the two differ), s) sync, q) quit. Sync
    saves `wifi.conf`, then makes the box exactly that list, in its order; the station it's
    on right now stays until it's off it. What changes, in `wifi.conf` and then on the box,
    is shown and confirmed first, including a router's own Travelmate entries with no station
    (each also named as a note above it), and a careful note when the uplink is disabled or
    given a new password. Quitting with changes asks. It needs a terminal;
    `WRT_YES`/`TPK_YES` don't answer it.
  - **Removing:** `wifi remove <name>` takes the network off the box and its line out of
    `wifi.conf`, so a later sync doesn't bring it back (refused while it's the uplink: then
    neither changes). Deleting it in `wifi edit`, or the line by hand, and syncing does the
    same. `wifi remove all` is the box only: it goes to ethernet, and `wifi.conf` keeps the
    list (and its passwords) for `wifi sync` to put back.
  - **`wifi add <name>`** puts it first in `wifi.conf` (a line it had is replaced), then
    syncs: the box and the list stay the same. It asks for the password (or reads one line
    of stdin); an open network takes `--open`, so an empty or missing answer is never taken
    for one.
  - **Passwords** go to the box over ssh's stdin, and into uci through `uci batch`'s
    stdin, never on a command line; a quote in one works.
- **What it broadcasts (OpenWrt):** `ap.conf`, the same kind of lines (the example is
  [ap.conf.example](ap.conf.example)). Either tool's `ap sync` makes an access point
  for each on the LAN, one of them on at a time: the first, unless you've switched to
  another listed one (LuCI, or `ap use <name>`), which stays on. `ap` lists them. It
  needs nothing installed first: a fresh OpenWrt with SSH is enough.
  - **Radios:** one radio is the client (the one the uplink is on now; with none, the
    2.4 GHz one), the others carry the access points, with the same name on each: an
    access point on the uplink's radio has to use its channel and may drop while it
    reconnects. `ap sync` takes the box's uplink entries off the access points' radios,
    and `wifi sync` keeps off them, while another radio is left. A box with one radio
    (the GL) shares it, and says so. `ap_radios=0,1` in the file says which yourself;
    `@2g`, `@5g` or `@6g` at the end of a line keeps that network to one band.
  - **The router's own access points:** one with a listed name is used as it is (only
    its on/off changes, noted in `/etc/owrt/aps-was`; taking its name off the list puts
    it back as it was). One with a name that isn't listed is left alone.
- **The README:** yours to write in. `tpk-ctl check` and `wrt-ctl check` keep one
  marked block (notes you write after it are kept too) with what they found: the model, the OS, on
  OpenWrt the ethernet ports, its roles, and when. The first `check` makes the README
  if there's none. The rest of the file is never touched. Nothing reads the block to
  decide anything: the tools ask the box each time.
- **A second role:** run the other tool's `new` with the box's name (`wrt-ctl new
  glmini1 10.10.10.10`, `tpk-ctl new glmini1`): it adds its folder beside the first, and
  keeps the Wi-Fi list that's there.
- Folders are 700 and files 600 (they hold keys and passwords). Nothing goes in this
  repository.

An older store's `fleet/pucks/` and `fleet/openwrt/` are moved here the first time
either tool runs (`home.migrate_appliances`: one folder per box, never overwriting).

The address ranges the roles use (a puck's links, its LAN's `10.100.n` map and its
own LAN's `10.101.n` (or `JUMP_PUCKLAN_MAP`) when it's a router too;
a router's tunnels use its servers' addresses) are in [NETWORKS.md](../NETWORKS.md).

## In This Folder

```
appliances/
  wifi.conf.example    the Wi-Fi list's example, for either tool
  ap.conf.example      the access points' example, for either tool (OpenWrt)
  tunnel-puck/         the puck role: its README, TROUBLESHOOTING, AI-RULES, examples/,
                       scripts/ (a Pi's and an
                       OpenWrt router's targets, the LuCI page)
  pucknet/             the link between the boxes when one is cabled into another: its
                       README and the helper every box gets, either tool's
  routers/openwrt/     an OpenWrt router: wrt (router.sh, the wrt helper, its LuCI page),
                       scripts/owrt-port (the ethernet port, either tool's),
                       and scripts/openwrt-lib.sh, what anything on OpenWrt shares
                       (packages, netifd, the wan zone, Travelmate's Wi-Fi), a puck too
```

Another router OS would be `routers/<os>/`, beside `openwrt/`. The Python is in
`wgt/tpk/` and `wgt/wrt/`, and what both share in `wgt/ctl/` (`applctl.py`, `applwifi.py`,
`appliance.py`, `home.py`, `menu.py`); the launchers are `bin/tpk-ctl` and `bin/wrt-ctl`.
