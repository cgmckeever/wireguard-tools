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

## In the Store

Each box has one folder in `~/wg-tunnels/fleet/appliances/` (`$WG_CONFIG_HOME`),
named for it, and a folder in it for each role it has:

```
fleet/appliances/glmini1/
  README.md            your notes, and a block the tools keep (below)
  wifi.conf            the Wi-Fi it joins: one list, whatever its roles
  ap.conf              OpenWrt: the Wi-Fi it broadcasts (its access points)
  puck/                it's a puck: puck.conf, gateways/<gateway>.conf (tpk-ctl)
  router/              it's a router: router.conf, backups/ (wrt-ctl)
```

- **One name per box:** the folder's name is the puck's name for `tpk-ctl` and the
  device's name for `wrt-ctl` (its tunnels are `devices/<name>/config/`). A puck's name
  is 10 characters at most (its interfaces' names hold it), so a box that's a puck too
  keeps to that.
- **One Wi-Fi list:** `wifi.conf` (`name::password` lines, most preferred first; the
  example is [wifi.conf.example](wifi.conf.example)). Either tool's `wifi sync` turns
  it into the box's Wi-Fi, to the same result: on OpenWrt, Travelmate's list of uplinks,
  named the same whichever tool ran; on a Pi, NetworkManager's saved networks.
- **What it broadcasts (OpenWrt):** `ap.conf`, the same kind of lines (the example is
  [ap.conf.example](ap.conf.example)). Either tool's `ap sync` makes an access point
  for each on the LAN, one of them on at a time: the first, unless you've switched to
  another listed one (LuCI, or `ap use <name>`), which stays on. `ap` lists them. It
  needs nothing installed first: a fresh OpenWrt with SSH is enough.
  - **Radios:** each network goes on the radios the Wi-Fi uplink isn't on, with the
    same name on each, since an access point on the uplink's radio has to use the
    uplink's channel and may drop while it reconnects. A box with one radio (the GL)
    gets them there anyway, and says so. `ap_radios=0,1` in the file says which
    yourself; `@2g` or `@5g` at the end of a line keeps that network to one band.
  - **The router's own access points:** one with a listed name is used as it is (only
    its on/off changes, noted in `/etc/owrt/aps-was`; taking its name off the list puts
    it back as it was). One with a name that isn't listed is left alone.
- **The README:** yours to write in. `tpk-ctl check` and `wrt-ctl check` keep one
  block at its end, marked by a comment, with what they found: the model, the OS, on
  OpenWrt the ethernet ports, its roles, and when. The first `check` makes the README
  if there's none. The rest of the file is never touched. Nothing reads the block to
  decide anything: the tools ask the box each time.
- **A second role:** run the other tool's `new` with the box's name (`wrt-ctl new
  glmini1 10.10.10.10`, `tpk-ctl new glmini1`): it adds its folder beside the first, and
  keeps the Wi-Fi list that's there.
- Folders are 700 and files 600 (they hold keys and passwords). Nothing goes in this
  repository.

Earlier, the store had `fleet/pucks/<puck>/` and `fleet/openwrt/<router>/`:
either tool moves them here the first time it runs, putting a box that was in both
in one folder, with one `wifi.conf` holding the networks of both (where a network's
password differed, the first list's is kept, and the other list is kept beside it as
`wifi.conf.router-was`). It never overwrites a file, and leaves a symlink where it is.
The store's `fleet/README-tools.md`, if it's still an earlier version unedited, becomes
the current one.

The address ranges the roles use (a puck's links and its LAN's `10.100.n` map;
a router's tunnels use its servers' addresses) are in [NETWORKS.md](../NETWORKS.md).

## In This Folder

```
appliances/
  wifi.conf.example    the Wi-Fi list's example, for either tool
  ap.conf.example      the access points' example, for either tool (OpenWrt)
  tunnel-puck/         the puck role: its README, examples/, scripts/ (a Pi's and an
                       OpenWrt router's targets, the LuCI page)
  routers/openwrt/     an OpenWrt router: wrt (router.sh, the wrt helper, its LuCI page),
                       and scripts/openwrt-lib.sh, what anything on OpenWrt shares
                       (packages, netifd, the wan zone, Travelmate's Wi-Fi), a puck too
```

Another router OS would be `routers/<os>/`, beside `openwrt/`. The Python is in
`wgt/tpk/` and `wgt/wrt/`; the launchers are `bin/tpk-ctl` and `bin/wrt-ctl`.
