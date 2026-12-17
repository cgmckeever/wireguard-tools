# openwrt: WireGuard Routing on an OpenWrt Router (wrt-ctl)

`bin/wrt-ctl` sets up an OpenWrt router as a **WireGuard client router**: its LAN
goes out through one WireGuard tunnel at a time, with a **kill switch** (with
it on, the LAN reaches the internet only through a tunnel; a
[split tunnel](#split-tunnels) in use lets the rest out the uplink). The
tunnels are the configs your wgt servers issue for the router, so wgt-ctl keeps
them current. A travel router (like fruitsalad-tm) that sends a hotel's network
through your own server or Cloudflare WARP is the case it's for.

This folder also holds the OpenWrt code that [tunnel-puck](../../tunnel-puck/README.md)
shares with it: `scripts/openwrt-lib.sh`.

## What You Need

- OpenWrt 22.03 or later (fw4), root ssh with your key. `init` installs what's
  missing on a bare one: WireGuard; with a `wifi.conf` (`new --wifi`, before `init`),
  Travelmate and curl too; with LuCI, its pages for them. The Wi-Fi commands need
  Travelmate, so make the `wifi.conf` before `init` (or run `init` again after). A fresh router with no uplink
  (nothing in its wan port) joins the first network in `wifi.conf` by itself first, to
  download them; `wifi sync` then hands the Wi-Fi to Travelmate.
- Configs for the router: `wrt-ctl <router> add <server>`, or any already in its
  device folder (from wgt-ctl, or a provider's like Proton's).
- This repository on your computer, with `python3` and `ssh`.

## Steps

From the checkout's top folder:

```sh
bin/wrt-ctl new fruitsalad-tm 10.20.30.1       # settings: fleet/appliances/fruitsalad-tm/router/router.conf
bin/wrt-ctl fruitsalad-tm check                # reads only: what's there, and anything that clashes
bin/wrt-ctl fruitsalad-tm init                 # hostname (its folder's name), packages, HTTPS off unless router.conf says on;
                                               # the network restarts once for WireGuard: wait ~30 s before the next step
bin/wrt-ctl fruitsalad-tm add dengar --exit chi-us   # two configs on dengar, WARP off and on (--warp on: one); it syncs:
                                               # the device's configs become its tunnels (sync again after a server changes them)
bin/wrt-ctl fruitsalad-tm use wg_dengar_wpchi  # the LAN goes out through it
bin/wrt-ctl fruitsalad-tm killswitch           # on now: use of a full tunnel turns it on (killswitch off: not required)
```

The router's name is its device name in the store. With only one router set up,
it can be left out; with several it asks, numbered (`WRT_ROUTER=<router>` is the default,
used as is with no terminal).

## Day to Day

Once the router is set up ([Steps](#steps) above), from the repository's top
(`bin/wrt-ctl <router> …`, or without the name while there's one router):

- **How is it?** `status`: each tunnel with its path (LAN → dengar → Chicago, IL
  (Proton, chi-us) → WARP), state, last handshake and traffic, the one in use, the kill switch, the
  uplink, the tunnel that's up, the web page (HTTPS or not), and the Wi-Fi uplink as
  Travelmate reports it (the network it's on and its status;
  `net cp` is a captive portal), then [pucknet](../../pucknet/README.md#checking-it): the boxes it's linked with, by name.
  LuCI's **Services > WireGuard Routing** page shows the tunnels, the kill switch, the
  ethernet port (with its button), the uplink, the Wi-Fi uplink and pucknet.
- **Switch tunnels:** `use <tunnel>`, or `use none`. On that page it's **Start** on a tunnel
  (`use <tunnel>`) and **Stop** on the one that's up (`use none`; how that differs from
  Startup's Stop: [In LuCI](#in-luci)). Do it here or there, not under Network > Interfaces.
- **The kill switch:** `killswitch on` (all traffic required through WireGuard) or `off`.
  With no tunnels at all it's **held off**, whatever you chose (status: `not used (no tunnels
  yet)`), so a router with nothing to go through never blocks its LAN unseen; your
  choice comes back with the first tunnel. Picking a tunnel sets it too: a full one
  (`use`, or the page's **Start**) turns it **on**, and a [split tunnel](#split-tunnels)
  holds it off while in use. Off by hand after (a hotel's login page) stays off, through
  reboots and the uplink coming back, until you next pick a full tunnel.
- **Its tunnels:** `add <server>` (a config from that server, then `sync`), `remove <server>
  <config>`, `sync` after a server changed them. Removing the last one, or syncing an
  empty folder, takes `--allow-empty`.
- **Only some networks through the tunnel** (the internet from the uplink):
  [Split Tunnels](#split-tunnels) (the kill switch steps aside by itself while one is in use).
- **Its Wi-Fi:** edit `fleet/appliances/<router>/wifi.conf` (what it joins) or `ap.conf`
  (what it broadcasts), then `wifi sync` or `ap sync`; or `wifi edit` (a numbered list,
  then push), or `wifi add <name>` (first in `wifi.conf`, then pushed; `--open` for no
  password). [Appliances](../../README.md#in-the-store) has both files.
- **Something feels off:** `check` (reads only: what's there, what would clash).

## In LuCI

- **Services > WireGuard Routing:** one row per tunnel, plus the kill switch, the ethernet
  port (and its button), the uplink, and the Wi-Fi uplink Travelmate reports (Services > Tunnel Puck shows the same two).
  - **Each tunnel's row:** its path, state, last handshake and traffic (received, sent,
    how long it's been up, its address, as Network > Interfaces shows them).
  - **The path:** the server; its jump as its place, with the provider and code in
    brackets ([label](../../../README.md#jumps)); WARP. A provider's own config shows by
    its file's name, and the config's full name shows when you point at the path:
    - LAN → bossk → WARP
    - LAN → dengar → Chicago, IL (Proton, chi-us) → WARP
    - LAN → proton (chicago-US-IL-802)
  - **Start:** on each tunnel that isn't up. It comes up, and the one up goes down; a full
    one turns the kill switch on, a split one holds it off.
  - **Stop:** on the one that's up. No tunnel is up after; with the kill switch on, the
    LAN has no internet, and the kill switch row says so.
  - **Kill switch:** its button. On: all traffic required through WireGuard; off: traffic
    is not required through WireGuard. While a split tunnel is in use, or there are no
    tunnels, there's no button: it says **not used** (above), and a full tunnel's **Start**
    turns it on.
  - **Split or full:** under each tunnel's path: **Split: only … through it** (the rest
    straight out) or **Full: all traffic through it**.
  - **Switch tunnels here, not under Network > Interfaces:** starting one there doesn't
    take the others down, and the router loses track of the one in use.
  - **Errors:** a command that fails stays on the page in red, with what the router said.
- **The page's Stop and Startup's Stop differ.** The page's **Stop** (`use none`) forgets
  the tunnel: none comes up at boot, or with Startup's Start, until a **Start** on the page.
  Startup's **Stop** (`wrt down`) keeps it: the page then shows **Start** on it, and Startup's
  Start or a reboot brings it back.
- **System > Startup:** `wrt-tunnel` (Start brings the chosen tunnel up, Stop takes
  every tunnel down until Start or the page's Start, Enable/Disable at boot) and `wrt-killswitch` (Start turns it on,
  Stop off; it shows Enabled while it's on, and keeps its state across reboots. While it's
  held off, with no tunnels or a split tunnel in use, it shows Disabled even when set on,
  and Start only records the choice).

Both run the helper `wrt-ctl` installs on the router, `/usr/local/sbin/wrt`, which is
also what `use`, `killswitch` and `status` run. After installing, log out of LuCI
and back in: a new page shows from the next login.

## How It Works

```
LAN device ──▶ router br-lan ──[rule: from the LAN, table 2600]──▶ wg_<tunnel> ══▶ your server ──▶ sites
                       │                                       (kill switch on, no tunnel: nothing)
                       └── the router's own traffic, main table ──▶ uplink (wan / Wi-Fi)
```

- **The router is a device in the store.** Its tunnels are the configs in
  `~/wg-tunnels/devices/<device>/config/`, the same folder wgt-ctl delivers every
  device's configs to. `wrt-ctl <router> add <server>` asks wgt-ctl for one (it
  runs `wgt-ctl <server> client add <device>`), and `sync` turns the folder into
  the router's tunnels. wireguard-tunnels' `warped.*` configs are left out: they run
  inside their carrier, on its Mac.
- **One tunnel at a time,** named like this, within Linux's 15 characters:
  `dengar.warp.fruitsalad-tm.conf` is `wg_dengar_wp`, `dengar.warp.chi-us…` is
  `wg_dengar_wpchi`, `proton.chicago-US-IL-802…` is `wg_proton_ch802`,
  `warp.fruitsalad-tm.conf` (WARP direct) is `wg_warp`. LuCI and `status` show
  each one's full name (`warp.chi-us.fruitsalad-tm on dengar`).
- **Its own routing table.** A tunnel's routes go into table 2600, and one rule
  (with its IPv6 twin) sends what arrives from the LAN there first. The main table (the uplink's default
  route, the router's own traffic and DNS, each tunnel's way to its server) is never
  touched, so switching tunnels never loses the uplink, and a
  [tunnel-puck](../../tunnel-puck/README.md) on the same router keeps its exit.
- **The kill switch.** On, the LAN forwards only into a tunnel: wrt's rule
  `wr_tun_ok` lets it into one, and `wr_block`, after it, rejects whatever else it
  sends on, to any zone. They're the firewall's first rules, so no rule or forwarding of
  the router's own lets the LAN out ahead of them, and the router's own sections are
  left as they are: with no tunnel up, the LAN has no internet. Off, `wr_block` is off
  and wrt's forwarding `wr_bypass` (LAN to wan) lets the LAN out. Connections
  already open when it goes on can carry on until they close. It also keeps the LAN
  from the router's other zones (a guest network, say), and from a hotel's login
  page: turn it off to log in, then on.
  - **With no tunnels, it's held off.** A router with nothing to go through would block
    its LAN with nothing to show why, so while wrt has no tunnels (a new router, or the
    last config removed) the switch is off whatever you chose. Your choice is kept
    (`/etc/wrt/killswitch`) and comes back with the first tunnel's `sync`; meanwhile
    `status` says "not used (no tunnels yet)", the page "not used: no tunnels yet". A
    tunnel that's down, or none in use (**Stop**), doesn't count: with tunnels there, on means on, and the LAN has no internet;
    `status` and the page say so ("on, and no tunnel up: the LAN has no internet …").
  - **With a split tunnel in use, it's held off too,** since the rest of a split tunnel's
    traffic is meant to go straight out the uplink. `use` (or the page's **Start**) of a
    full tunnel turns it on; **Stop** brings your choice back. `status` says "not used (a
    split tunnel is in use …)", and the page shows no kill switch button meanwhile.
- **DNS goes through the tunnel too.** LAN devices ask the router, and the router's
  own lookups (dnsmasq asking upstream for them) are marked and follow wrt's table:
  with a tunnel in use they go through it, to its DNS server (WARP's 1.1.1.1, Proton's
  10.2.0.1 inside the tunnel) or any other, and the uplink's network sees none of them.
  With no tunnel up, they go out the uplink as before, which a hotel's login page needs.
  A [split tunnel](#split-tunnels) takes only its own networks, so its lookups go out
  the uplink, mostly even when the DNS server is one of them (below).
- **The device networks.** A config's `# device-network:` line (wgt's static
  addresses on its server, `10.9.S.0/24`) lets ssh and ping reach the router through
  its tunnel; with configs from several servers, each one's network is let in.
- **Reaching the router through its tunnel** (router.conf's `SSH` at a `10.9.S` address)?
  Anything that takes that tunnel down cuts you off until someone on its LAN starts one:
  `use none` or the page's Stop (it stays down after a reboot), `use` of another server's
  tunnel, `undo`, `sync --allow-empty`, or removing the tunnel in use. Use Startup's Stop
  instead (a reboot brings it back), or keep a LAN or Wi-Fi way in.

## Split Tunnels

A tunnel takes what its config's `AllowedIPs` lists, and nothing else: those networks
are the tunnel's routes in table 2600. With the default `0.0.0.0/0, ::/0` that's
everything. With a narrower list (a puck's LAN, your home network) only those go
through it, and everything else the LAN sends finds no route in table 2600, so it falls
through to the main table and out the uplink, like the router's own traffic. (`status`'s
path says `some routes` for a routes-only jump, a puck-LAN or LAN-only one, and
`(split: …)` for a narrowed `AllowedIPs`.)

```sh
# a new config with only those networks (wgt client add's options pass through; add syncs by itself):
bin/wrt-ctl mcnugget add dengar --exit frui-p --allowed-ips "192.168.101.0/24, 10.9.1.0/24"   # dengar is server 1
# or an existing config: new keys with the narrower list, then sync:
bin/wgt-ctl dengar client rotate frui-p.mcnugget --allowed-ips "192.168.101.0/24, 10.9.1.0/24"
bin/wrt-ctl mcnugget sync
# put it in use (or the page's Start): the kill switch steps aside
bin/wrt-ctl mcnugget use wg_dengar_fruip
# a full config beside it, to switch to: everything through dengar, the kill switch back on
bin/wrt-ctl mcnugget add dengar --warp off
bin/wrt-ctl mcnugget use wg_dengar
```

- **The kill switch steps aside by itself.** While a split tunnel is in use, it's held off
  whatever you chose (on, `wr_block` would reject everything outside the tunnel, so the LAN
  would reach only the tunnel's networks), and `wr_bypass` lets the rest out the uplink.
  Pick a full tunnel (`use`, or the page's **Start**) and it's turned on. So one router
  can have a split tunnel and a full one, and switching between them on the page is the
  whole toggle, the kill switch following. Set **off** by hand, everything goes out
  unprotected whenever no tunnel is up or none is in use. With it **on**, **Stop** (none
  in use) leaves the LAN with no internet: to drop a split tunnel and keep the internet,
  **Start** a full one, or set it off first.
- **Which is which:** `status` adds `(split: <networks>)` to a split tunnel's path; the
  page says **Split: only … through it** or **Full: all traffic through it** under each.
- **DNS goes out the uplink, the hotel's network seeing the names.** The LAN asks the
  router, and dnsmasq asks two servers: the tunnel's (`DNS`, wgt's default `1.1.1.1`)
  and the uplink's. The tunnel's goes through the tunnel only if it's in the list, and
  even then dnsmasq mostly asks whichever answers faster, the uplink's. A split tunnel
  is for reaching networks, not for keeping lookups private.
- **IPv6** leaves through the uplink unless the list has `::/0` or your IPv6 subnet, if
  the uplink has any. A hotel's often has none: the LAN has only the router's own
  addresses (`fd..`), the router has no IPv6 route out, and devices use IPv4.
- **Going back:** `rotate` with `--allowed-ips "0.0.0.0/0, ::/0"`, then `sync`; or keep
  both, a split config and a full one (`add <server>` without `--allowed-ips`), and switch.

What to list, and the other ways to set it: the main README's
[Split tunnels](../../../README.md#split-tunnels).

## A Router That's Also a Tunnel Puck

One OpenWrt router can be both: a wrt router (its LAN through a tunnel, with the kill
switch) and a [tunnel-puck](../../tunnel-puck/README.md) (a gateway's clients exit from
its network). Tested on a GL.iNet GL-AR300M16 with both, and a Raspberry Pi puck on its
LAN. They keep out of each other's way:

- **wrt's tunnels and kill switch are for the LAN's traffic only** ("all traffic" on
  the page means the LAN's). The puck's link and jumps are the router's own traffic,
  so they go out the uplink whatever wrt does: with a wrt tunnel up, or the kill
  switch on with none, the puck's clients still exit from the router's own network.
- **A puck on the LAN** (a Pi plugged into the router) is a LAN device like any other:
  with a tunnel up, its clients exit where that tunnel does; with the kill switch on
  and no tunnel, it has no internet (its link goes down too).
- **One box, one folder:** its name (a puck goes by a short one on its links when it's
  over 10 characters, `PUCK_NAME`), and its
  one Wi-Fi list, are the box's ([appliances](../../README.md)); every uplink is in the
  wan zone ([the shared code](#the-shared-code)), so either serves both.
- **Either order:** `tpk-ctl <box> init` and `gateway add`, or `wrt-ctl <box> init` and
  `sync`, first; each keeps to its own sections (`tpk_*`, `wr_*`), the Wi-Fi is the box's
  (`owrt_*`, the same from either), and a step of one leaves the other's, and the box's own
  lan and wan zones, as they were (`tests/test_puck_shell.py` runs both on one box). One
  `init` is enough for WireGuard's network restart; do it before a tunnel carries anything.
- **LuCI has both pages:** Services > WireGuard Routing and Services > Tunnel Puck.
- **Ethernet:** the port is the box's, like the Wi-Fi: `port` of either tool (or either
  page's button) moves it, to the same result. On a two-port router, `port lan` makes the
  wan port a second LAN port (with a Wi-Fi uplink), and `port wan` the uplink again.

## Reaching a Router Cabled into Another Box

`sync` also sets up [pucknet](../../pucknet/README.md): cable this router's WAN into another
of your boxes' LAN (or another box into this one's), and each reaches the other at
`10.102.0.<slot>` and its LAN at `10.102.<slot>.x`, the kill switch on or not. `wrt-ctl
<router> pucknet join|host on|off` turns either side off. When `router.conf`'s `SSH` doesn't answer, wrt-ctl
tries the router's pucknet address, and says so.

## Other WireGuard Interfaces on the Router

wrt runs one of its own tunnels at a time, and keeps its hands off the rest, with one
exception: another WireGuard interface that **takes the default route** (a hand-made
VPN: a peer with the whole internet, `0.0.0.0/0`, `::/0` or the halves `0.0.0.0/1` and
`128.0.0.0/1`, and its routes allowed; not one routing into a table of its own, or a
disabled peer). `check` reports it the same way. Left up, it pulls the
router's own traffic, and wrt's tunnels with it, into that VPN.

- **Whenever a wrt tunnel comes up**, such an interface goes down first: on **Start**
  (the page; `wrt-ctl <router> use <tunnel>`), at **boot** (`wrt-tunnel` brings the
  tunnel in use back), and on `wrt-tunnel`'s **Start**. It's taken down for now, its
  settings unchanged, and the log says which.
- **It's left alone** with no tunnel in use (`use none`), with `wrt-tunnel` stopped or
  disabled, and when you bring it up yourself while the tunnel is up (the next Start, or
  the tunnel coming back after an uplink change, takes it down again).
- **One that starts at boot** is up for the few seconds before `wrt-tunnel` starts:
  the router's own traffic goes through it then (and the LAN's, unless the kill switch
  is on: it keeps the LAN from that interface's zone). `check` warns about it; turn its "Bring up on boot"
  off (Network > Interfaces > it > Edit) if you only want wrt's.
- **Never touched:** WireGuard interfaces that don't take the default route, like a
  tunnel-puck's link and jumps (`wgpk*`) or a tunnel to one network.

## Notes

- **DNS with the kill switch on and no tunnel:** the LAN has no internet, but the
  router's own lookups still go out the uplink (so a login page can be reached once the
  kill switch is off). The router's other traffic (its clock, packages) always uses the
  uplink.
- **One ethernet port:** it starts in the LAN bridge; `port wan` makes it the uplink (a
  hotel's wired jack, or another of your boxes' LAN for [pucknet](../../pucknet/README.md)),
  `port lan` puts it back: refused while that port carries the uplink (unplug its cable
  first). As the uplink it comes **behind Wi-Fi** by default (`port priority low`): Wi-Fi
  is the internet, and the cable a backup and the way to chain boxes. `port priority high`
  puts it ahead while its cable is live (a hotel's wired jack). The box keeps the choice,
  whichever tool sets it. A tunnel that comes up while the better uplink is down (a
  Wi-Fi drop during a sync) is routed to its server through the other one, and OpenWrt
  keeps it there; when the better one comes back, the box restarts that tunnel through it
  (`owrt-port endpoints`, from `/etc/hotplug.d/iface/92-owrt-uplinks`), so a tunnel
  doesn't stay dead on a cable to a box with no internet. A tunnel that comes up onto the
  worse one after that check is moved as it comes up.
- **A router set up by hand first:** rename a hand-made `wg_` tunnel whose name a
  config's tunnel would take (`sync` refuses it; `check` says CLASH if it takes the default route, else INFO), and set any other
  that takes the default route to stay off at boot (`check` WARNs; starting a tunnel takes it down
  anyway); keep a copy
  first: `sysupgrade -b` on the router makes an archive of every setting; keep it
  in `fleet/appliances/<router>/router/backups/` (it holds private keys).

## The Box's Own Settings

A small router (fruitsalad-tm: 64 MB, one slow core, 1.8 MB of flash) carries the
tunnels, Travelmate and LuCI, with little to spare. `router.conf` says how the rest of it
runs; `init` and `settings` set it, each only where it differs, and a setting left out
takes the default:

| Setting | Default | What it is |
|---|---|---|
| `HTTPS` | `off` | the web page over HTTPS (`on`: plain HTTP is sent there) or plain HTTP only, as `https` sets it (TLS in software is slow) |
| `TRAVELMATE_PROACTIVE` | `off` | `on`: Travelmate keeps looking for a better listed network while connected, restarting the radio to look (the box's own access points with it); `off`: it stays on the one it has until that drops |
| `WG_WATCHDOG` | `5` | minutes between runs of OpenWrt's `wireguard_watchdog` (it re-resolves idle peers' endpoints), 1-60, or `off`: the one cron line for it (a hand-made one is replaced). Every minute, with no uplink, its lookups outlast the minute and pile up |
| `LOG_KB` | `128` | the log kept on flash across reboots (`/etc/owrt/log/messages`, logd's file: up to half of it, then that half moves to `.old`), 16-4096 KB, never more than a quarter of the flash that's free (counted at each `settings`; too little for 16 KB and it's left as it was); cron's line for each job it starts is left out. `off`: memory only again, the file deleted. A log file the router already keeps is left alone |
| `LOG_KEEP` | `10` | 1-100: how many fetched logs `log` keeps in `fleet/appliances/<router>/log/` (this computer's: `init` and `settings` don't send it) |

Without a kept log, a reboot loses why it happened: the log is in memory. With one, it's
the first thing to fetch after a box restarts by itself (`wrt-ctl <router> log`).

## Commands

**A menu:** run `bin/wrt-ctl` with no arguments at a terminal (or `wrt-ctl menu`, which
needs a terminal). Pick the router (with several; `r` at the topics changes it), then a
topic (Everyday, Wi-Fi uplink, Wi-Fi hotspot, Tunnels, Settings, Maintenance, Set up / take
down), then what to do, each a short numbered list on a clean screen (`b` goes back, `q`
quits); tunnels, configs and servers are picked
from what `~/wg-tunnels` has. Each choice shows the command it stands for; a reboot asks
first. Piped or in a script, nothing changes.

| Command | Does |
|---|---|
| `new <router> [<address>] [--wifi]` | its settings, `fleet/appliances/<router>/router/router.conf` (and `wifi.conf`) |
| `config` | the settings, and the tunnels the device's configs would make on a first sync (a router keeps the names it has: `status`, or `use` with no tunnel, shows those) |
| `check` | reads only, on the router: release, fw4, the clock, flash, packages, netifd's WireGuard, the LAN and wan zones, other WireGuard interfaces (a clash if one takes the default route under a `wg_` name; `sync` never replaces one that isn't wrt's), Wi-Fi; then notes what it found in the box's `README.md` block |
| `settings` | the box's own settings from `router.conf` ([The Box's Own Settings](#the-boxs-own-settings)), only those; `init` sets them too |
| `log [fetch\|tail]` | `fetch` (the default): the box's log (the one kept on flash, its older half first; else the one in memory) into `fleet/appliances/<router>/log/<router>.<YYYYmmdd-HHMMSS>.log`, mode 600, the newest `LOG_KEEP` kept; `tail`: follow it live (`logread -f`) until Ctrl-C |
| `init` | the box's hostname (LuCI's header and tab) set to its folder's name, as stored (`fleet/appliances/<name>`), each time; the packages; the box's own settings; restarts the network once if netifd hasn't WireGuard yet |
| `sync [--allow-empty]` | the device's configs become its tunnels (a config gone: its tunnel goes; a tunnel keeps its name); the helper, services, hook and page. A new router with no configs yet gets all of it but the tunnels. A folder that can't be read, or is missing while the router has tunnels, stops; an empty one with tunnels needs `--allow-empty` (every tunnel goes and the kill switch is held off) |
| `add <server> [<wgt client add options>]` | a config for the router on that server, through wgt-ctl, then `sync` |
| `remove <server> <config> [--allow-empty]` | that config off the server, through wgt-ctl, then `sync`; the router's last config needs `--allow-empty`, checked before the server changes |
| `use [<tunnel>\|none]` | (no tunnel given, at a terminal: asks, from the router's own tunnels) the LAN goes out through that tunnel (the others down), or none; any other WireGuard interface that takes the default route goes down too ([Other WireGuard Interfaces](#other-wireguard-interfaces-on-the-router)) |
| `killswitch [on\|off]` | on: all traffic required through WireGuard; off: traffic is not required through WireGuard; no argument: which it is |
| `status [--watch [<seconds>]]` | the tunnels, the one in use, the kill switch, the uplink, the tunnel that's up, the web page, the Wi-Fi uplink Travelmate reports; `--watch`: redrawn every 5 seconds (or `<seconds>`) until Ctrl-C |
| `wifi [list]`, `wifi add <name> [--open]`, `wifi remove <name>\|all`, `wifi on\|off <name>`, `wifi edit`, `wifi sync` | the router's Wi-Fi uplinks through Travelmate, from `fleet/appliances/<router>/wifi.conf` ([Appliances](../../README.md#in-the-store)). `add` puts it first in `wifi.conf` (asking for the password, or reading one line of stdin; an open network takes `--open`), then syncs. Travelmate's captive-portal handling is on, unless wifi.conf has a `captive=off` line. `on`/`off` take away or add a `!` before its line (off: saved, never joined), then sync (off on the uplink right now: left on, said, until a sync while it isn't); `edit` shows `wifi.conf`'s networks, numbered, beside what the router has now and what a sync does there (one only the router has is removed, unless you keep it); its sync saves `wifi.conf` and makes the router exactly that list: the router's own entries and stations go (stations are shown as networks to keep; entries with no station are named before it asks), the station it's on right now stays until it's off it, and `wifi remove all` has nothing left to put back. It needs a terminal. `remove <name>` takes it off the router and out of `wifi.conf`; `remove all`, the router only (the list stays for `sync`). `sync` refuses an empty list; `remove` refuses the network that's the uplink right now (`all` too). While the router has Wi-Fi stations of its own (until a `wifi edit` sync removes them), `sync`, `add` and `on`/`off` name them and ask first, each time (`WRT_YES=1`: yes) |
| `ap [list]`, `ap sync`, `ap use <name>` | the Wi-Fi it broadcasts, from `fleet/appliances/<router>/ap.conf` (the first is on; see [Appliances](../../README.md)); needs nothing installed first |
| `https [on\|off]` | LuCI's page over HTTPS (on: plain HTTP is sent there) or plain HTTP only (off: nothing on 443). A small router does TLS in software, 0.3–1 s a connection, so off is much quicker. One of the router's own settings (`uhttpd.main`), changed by `https`, and at `init`/`settings` as router.conf's `HTTPS` says (default off: a stock router's HTTPS goes at the first `init`); no argument shows which it is |
| `lan [<address>/<bits>]` | the box's LAN address (`network.lan.ipaddr`), like `192.168.100.1/24`; no argument: what it is. Asks first: a session over the LAN ends, and the LAN's devices need a new address (unplug and replug, or renew the lease). Refused when it overlaps the uplink's network, the tools' ranges ([NETWORKS.md](../../../NETWORKS.md)) or a puck's own-LAN map (`JUMP_PUCKLAN_MAP`). The box's settings that reach it at the old address follow (`router.conf`'s `SSH`, and `puck.conf`'s `SSH_LAN` on a box that's a puck too); one naming it by hostname is left. So does ssh's key for it (`~/.ssh/known_hosts`: the key known at the old address, known at the new one too; a different key already there is left, with a warning). tunnel-puck's `lan` is the same |
| `port [wan\|lan]` | the box's ethernet port (tunnel-puck's `port` is the same): one port, in the LAN or the uplink (`wan` asks first: a session over that cable ends); two, the wan port the uplink or a second LAN port; no argument: which it is. `lan` is refused while that port carries the uplink (unplug its cable first; a two-port router needs a Wi-Fi uplink).  The page has the button, and System > Startup `owrt-port` (Start: the uplink, Stop: the LAN) |
| `port priority [high\|low]` | one port: the port as an uplink behind Wi-Fi (`low`, the default) or ahead of it while its cable is live (`high`); no argument: which it is. Kept on the box (`/etc/owrt/port-priority`), so it holds whenever the port becomes the uplink; changed while it is, the route changes at once. `high` warns of an uplink with no metric, or one of 10 or less, which the port can't come ahead of. Refused on a two-port router: its wan port keeps network `wan`'s metric |
| `pucknet [join\|host on\|off \| revoke \| psk new \| secret new]` | [pucknet](../../pucknet/README.md), the link between your boxes: bring it up to date without a full `sync`; turn the router's side on or off; retire a lost box's slot; a new fleet PresharedKey or secret (tunnel-puck's `pucknet` is the same) |
| `ssh [<command>]`, `reboot` | a shell or a command on it; restart it |
| `undo` | asks first, then takes off its tunnels, zone, rules, kill switch, services, hook and page. Wi-Fi, the port as it's set, the hostname and the settings stay |

`WRT_YES=1` answers its questions yes (and passes `--yes` to wgt-ctl's `client add`
and `remove`), except `wifi edit`'s, which needs a terminal; it never stands in for
`--allow-empty`. `WGT_NO_MENU=1` keeps the no-argument run out of the menu. `WRT_DRY_RUN=1` shows what would run.

## What It Changes on the Router

wrt has no address ranges of its own: its tunnels use their servers' client addresses
([NETWORKS.md](../../../NETWORKS.md) has every range the tools use).

Only what's its own, by name: its tunnels (interfaces `wg_*` whose peer it
described, `wrt: …`, so a `wg_` interface made by hand is never taken for one), uci
sections named `wr_*`, `/etc/wrt`, the box's Wi-Fi (`owrt_*` and `/etc/owrt/`, shared
with tunnel-puck), and its Wi-Fi uplink's entry in the wan zone; and the box's hostname, at `init`,
and its own settings that `router.conf` names, at `init` and `settings`. The router's own
Wi-Fi settings change too: Travelmate's global switches, its own entries and stations
(off while the list is in charge; a `wifi edit` sync deletes them), its own access points
with a listed name (on/off only, how they were noted in `/etc/owrt/aps-was`), and at a
first Wi-Fi with no uplink, a radio turned on and open access points off. Starting a tunnel (the
page's Start, or `use`) also takes down,
for now, another WireGuard interface that takes the default route
([Other WireGuard Interfaces](#other-wireguard-interfaces-on-the-router)).

| What | Made by | What it is |
|---|---|---|
| uci `network.wg_*`, `wg_*_peer` | `sync` | each tunnel, from its config (`auto 0`: `use` brings one up) |
| uci `network.wr_lan`, `wr_lan6` | `sync` | the rules: what arrives from the LAN looks up table 2600 first (IPv4, IPv6) |
| uci `network.wr_dns`, `wr_dns6`; `/usr/share/nftables.d/chain-pre/mangle_output/91-wrt-dns.nft` | `sync` | the router's own DNS: fw4 marks it (0x2600), and marked traffic looks up table 2600 first |
| uci `firewall.wr_tun_zone`, `wr_fwd_lan`, `wr_bypass`, `wr_tun_ok`, `wr_block` | `sync` | the tunnels' zone (masquerading), the LAN's way into it, its way straight out, and the kill switch's two rules ahead of everything |
| uci `firewall.wr_devnet_ssh`, `wr_devnet_ping` | `sync` | ssh and ping from the device networks through a tunnel |
| uci `firewall.wr_pucknet_ok`, `network.wr_pucknet` | `sync` | pucknet: the LAN into it with the kill switch on, and its addresses (`10.102.0.0/16`) off the tunnels (priority 2580) |
| pucknet: uci `network.pucknet*`, `firewall.pn_*`, `/etc/pucknet/`, `/usr/local/sbin/pucknet`, `/etc/init.d/pucknet` (the minute check), its hook and fw4 includes | `sync`, `pucknet` | the link between the boxes, the box's (tunnel-puck's `pucknet` makes the same): [its README](../../pucknet/README.md#on-the-box) lists each; `undo` leaves it while tunnel-puck is on the box |
| `/etc/wrt/` | `sync`, `use`, `killswitch` | the tunnels' configs (mode 600) and descriptions, the one in use, the kill switch as chosen |
| `/usr/local/sbin/wrt`, `/etc/init.d/wrt-tunnel`, `/etc/init.d/wrt-killswitch`, `/etc/hotplug.d/iface/91-wrt` | `sync` | the helper, the Startup services, and the hook that brings the tunnel in use back when an uplink comes up |
| LuCI's WireGuard Routing page (view, menu entry, ACL) | `sync` | where LuCI is installed |
| uci `travelmate.owrt_up_*`, `wireless.owrt_sta_*`, `/etc/owrt/stations-was`, `/etc/owrt/uplinks-was` | `wifi`, `init` | the box's Wi-Fi: the same names whichever tool syncs it ([shared code](#the-shared-code)) |
| `/usr/local/sbin/owrt-wifi`, its line in `/etc/crontabs/root`, `/lib/upgrade/keep.d/owrt-wifi` | `wifi`, `init` | every 10 minutes, switches a network the list has on (uci `owrt_on` on its Travelmate entry) back on when Travelmate gave up on it (3 failed joins); `wifi remove all` takes them away |
| uci `wireless.owrt_ap_*`, `/etc/owrt/aps-was` | `ap sync`, `ap use` | the box's access points, and how the router's own of the same name were (on/off) |
| uci `network.owrt_wwan`, an entry in the wan zone's networks | `wifi`, `init` | only on a router without an uplink network of its own: Travelmate's, in the router's wan zone as Travelmate puts its own (`wifi remove all` takes both away) |
| `/usr/local/sbin/owrt-port`, `/etc/init.d/owrt-port`, `/etc/hotplug.d/iface/92-owrt-uplinks` | `sync` (tunnel-puck's `link` too) | the box's port helper, its Startup switch, and the hook that restarts a tunnel left on a worse uplink when the better one, or that tunnel, comes up; `undo` leaves them while the port is moved, or the other tool is there |
| uci `network.owrt_wan` (in the wan zone), `/etc/owrt/port-lan` | `port wan` | a one-port router: the port as the uplink (metric 1000, behind Wi-Fi; 10 at priority high), and the port it took from the LAN bridge |
| `/etc/owrt/port-priority` | `port priority high` | the port's priority as an uplink: there, `high`; gone, `low` |
| `wan`/`wan6` off, the wan port in `br-lan`, `/etc/owrt/wan-port` | `port lan` | a two-port router: its wan port as a LAN port, and how wan and wan6 were |
| uci `network.lan.ipaddr` (`netmask` dropped) | `lan <address>/<bits>` | the router's LAN address, only when asked; `undo` leaves it |
| uci `system.@system[0].hostname` | `init` | the box's hostname: its folder's name (`fleet/appliances/<name>`), each time; `undo` leaves it |
| uci `uhttpd.main` (HTTPS), `travelmate.global.trm_proactive`; the `wireguard_watchdog` line of `/etc/crontabs/root` | `init`, `settings` | as `router.conf` says ([The Box's Own Settings](#the-boxs-own-settings)); `undo` leaves them |
| uci `system.@system[0].log_file`, `log_size`, `log_buffer_size`, `cronloglevel`; `/etc/owrt/log/messages`, `.old` | `init`, `settings` (`LOG_KB`) | the log kept on flash; `LOG_KB="off"` takes it all back (the memory buffer its size); `undo` leaves it |
| `/lib/upgrade/keep.d/wrt`, `/lib/upgrade/keep.d/owrt` (the port helper's) | `sync` | its files, listed so the router's backups (`sysupgrade -b`, LuCI's Backup) and a reflash that keeps settings carry them (`/etc/config` is kept anyway); `undo` takes them away |

## The Shared Code

Every uplink is in the router's **wan zone**: the router's own, and any network a tool
makes for one (the box's Wi-Fi uplink `owrt_wwan`, its port `owrt_wan`), as Travelmate
puts its own. So whatever forwards to wan (a puck's jumps, wrt's way out) reaches the
uplink in use, and a puck and a wrt router can share a box. Adding that entry, and
taking it out again, is one of the changes the tools make to sections that aren't theirs
(the others are above: the hostname, the box's own settings, the router's own Wi-Fi).
An older install's own uplink zone (`wr_up`, `tpk_up`) is moved into wan.

`scripts/openwrt-lib.sh` is what OpenWrt targets share, streamed ahead of each
tool's own script: packages and the clock (apk refuses its lists while a router
without a battery is at its build date), netifd's protocols (it reads them only when
it starts, so `init` restarts the network once), firewall helpers, Wi-Fi through
Travelmate, the access points, and the ethernet port (its helper `scripts/owrt-port`,
installed by either tool). The Wi-Fi's and the port's names are the box's, not a tool's
(`owrt_*`, notes in `/etc/owrt/`), so tunnel-puck and wrt sync the same `wifi.conf` to
the same result, and move the port the same way. What a sync does with the router's own stations and Travelmate entries
(a station it has for a listed network is used as it is; its entries for other networks
are switched off while the list is in charge, and `wifi remove all` puts them back, unless
a `wifi edit` sync deleted them) is
written once, at the top of its Wi-Fi section. Each tool's other sections keep its own
prefix (tunnel-puck's `tpk_*`, wrt's `wr_*`).
