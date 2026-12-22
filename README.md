# wireguard-tools

*Manage your own WireGuard VPN servers, and choose how each tunnel exits*

**wireguard-tools** turns a plain Debian or Ubuntu VPS into a WireGuard VPN server, and runs one or
many of them from your own machine. Each device gets configs that choose how its traffic leaves:
straight out of your server, through [Cloudflare WARP](https://1.1.1.1/), or through a **jump**
(a VPN provider's server, or another of yours, in a city you pick). If a way out goes down, its
traffic is blocked instead of leaking out another way. You also get backups, a change history,
and setup that's safe to re-run. It's for people who run their own WireGuard servers and want
more than one exit without hand-editing `wg0.conf`.

This is *not* the WireGuard project's `wireguard-tools` package (`wg` and `wg-quick`, from
Homebrew or apt). This repo installs that package and builds on it.

Its companion, [wireguard-tunnels](https://github.com/cgmckeever/wireguard-tunnels), runs the
client side on a Mac and on phones. Both keep their files in one private folder, `~/wg-tunnels`.
This repo uses that folder even without the companion ([Your servers](#your-servers)).

## Contents

- [Overview](#overview): what each part does, [terms](#terms), [why route through Cloudflare?](#why-route-through-cloudflare)
- [Quick start](#quick-start): from your own machine, or [on the server itself](#or-on-the-server-itself); [conventions](#conventions)
- [Server management](#server-management): [devices and configs](#devices-and-configs), [jumps](#jumps), [backups](#check-back-up-restore-clean-up), [history](#history-what-changed-when-and-who-did-it)
- [Fleet management](#fleet-management): many servers from your machine, [moving one](#moving-or-rebuilding-a-server), [updating them](#updating-servers)
- [Pucks and OpenWrt routers](#pucks-and-openwrt-routers): Tunnel Puck and OpenWrt, their own READMEs
- [Troubleshooting](TROUBLESHOOTING.md) · [Reference](docs/reference.md) (settings, how it works) · [Development](#development)

## Overview

wireguard-tools sets up and runs WireGuard VPN servers: one, or a fleet of them
driven from your own machine. `wgt` turns a bare Debian 11+ / Ubuntu 20.04+
server (amd64 or arm64) into a WireGuard server and manages it; `wgt-ctl` runs
the same commands on every server over SSH, and also adds new servers, updates
them, fetches backups and moves a server to a new machine.

- **Servers:** setup that's safe to re-run (and `wgt rollback`), backups and
  restore, a [history](#history-what-changed-when-and-who-did-it) of every
  change, and [updates](#updating-servers) across the fleet.
- **Devices:** configs with QR codes, each device isolated until you put it in a
  [group](#groups-who-can-reach-what), [static addresses](#static-device-addresses)
  that match across servers, and [copies on your machine](#configs-on-your-machine).
- **Exits:** a plain WireGuard server sends traffic out through its own IP.
  A config can instead leave through a **jump**: another server elsewhere, such
  as a Proton VPN server in Paris or one of your own, that the WireGuard Server
  connects to as a client. It can also go through
  [Cloudflare WARP](https://1.1.1.1/) (Cloudflare's free VPN service; the server
  registers its own free account), on its own or inside a jump.
  [Why route through Cloudflare?](#why-route-through-cloudflare)

A WireGuard network is a private network, like your home LAN: each config is a
key to it, so give configs only to your own devices and to people you'd let onto
your LAN. Inside it, a device starts out isolated: it has the internet, but can't
reach other devices or the WireGuard Server's tunnel addresses until you put it in
a [group](#groups-who-can-reach-what). Services on the server's public IP stay
reachable from any device.

### Terms

The commands and tables say **client** for a config (`wgt client add phone` makes a
device's configs).

| Term | Means |
|---|---|
| **WireGuard Server** (*the server* below) | the machine you ran `wgt setup` on. `host` is its name as an exit |
| **device** | a phone, laptop or router that connects to a WireGuard Server. The `wgt client` commands manage its configs |
| **config** | one WireGuard tunnel for a device, with its own key and address. A device can have several; it picks its way out by turning on one of them in its WireGuard app. Configs belong to one WireGuard Server: a device using two servers has configs on each. |
| **exit** | where a config's traffic leaves: **`host`** (the WireGuard Server) or a **jump**. |
| **WARP / plain** | a `warp.` config's traffic also goes through Cloudflare WARP; a plain config's doesn't |
| **jump** | another server that configs can leave through instead of the WireGuard Server: a VPN provider's (such as Proton VPN in Paris) or one of yours. The WireGuard Server connects to it as a client. Each jump has a short code, like `par-fr` ([Jumps](#jumps)) |
| **jump file** | the WireGuard file that connects the WireGuard Server to a jump, from a VPN provider or your own server. It isn't a device config |
| **fail closed** | when a config's way out (WARP or a jump) is down, its traffic is blocked. It is never sent out another way, such as the server's own IP |
| **watchdog** | a background timer on the server (every 10-30s). The watchdogs bring jumps up and down as configs use them, point static addresses at the config in use, and bring a way out back when it drops |

A config's name says which way it goes: `[warp.][<jump>.]<device>`. For a
device called `laptop` and a jump called `par-fr` (Paris):

| config | traffic leaves | sites see |
|---|---|---|
| `laptop` | the WireGuard Server | the server's IP: a plain, fast VPN |
| `warp.laptop` | the WireGuard Server, through WARP | a Cloudflare IP near the server |
| `par-fr.laptop` | the `par-fr` jump | the jump's IP |
| `warp.par-fr.laptop` | the `par-fr` jump, through WARP | a Cloudflare IP near the jump (such as Paris) |

```
laptop:             laptop -> server -> sites
warp.laptop:        laptop -> server -> WARP -> sites
par-fr.laptop:      laptop -> server -> par-fr jump -> sites
warp.par-fr.laptop: laptop -> server -> par-fr jump -> WARP (Cloudflare, Paris) -> sites
```

### Why route through Cloudflare?

A VPS's public IP is a datacenter address, and sites treat those with
suspicion: more CAPTCHAs, "unusual traffic" pages and outright blocks, as
they do with commercial VPN ranges. Through WARP, traffic leaves from
Cloudflare's network instead:

- **Sites see a Cloudflare IP, not your VPS.** WARP addresses are shared by
  millions of ordinary WARP users, so they're rarely blocked, and your server's
  own IP (tied to your hosting account) never shows up in their logs.
- **Your provider sees one encrypted tunnel to Cloudflare** (or, through a
  jump, to the jump), not which sites your devices visit.
- **IPv6 for devices even on an IPv4-only VPS**, through WARP's own IPv6.
- **You pick the location.** WARP exits near where it's entered: the WireGuard Server,
  or a [jump](#jumps) in another city (sites see somewhere such as Paris),
  still looking like an ordinary Cloudflare user rather than a VPN.
- **Fail closed:** if WARP or a jump goes down, its configs are blocked rather
  than quietly falling back to the VPS's IP.

The trade-offs: an extra hop (a few milliseconds for WARP, as Cloudflare is
close to most datacenters; more for a distant jump), Cloudflare sees where
traffic goes instead of your provider, and a few sites block WARP too (switch
the device to its plain config for those). It hides your server, not you: it
isn't an anonymity tool.

## Quick start

The usual way, for one server or many, is to drive them from your own machine with `wgt-ctl`.
You need macOS or Linux with Python 3.8+, and SSH as root to the server.

1. **Get the tools:** `git clone https://github.com/cgmckeever/wireguard-tools.git ~/wireguard-tools`,
   then put its `bin/` on your PATH (or `alias wgt-ctl=~/wireguard-tools/bin/wgt-ctl`;
   more in [Your servers](#your-servers)).
2. **Open UDP 51820** (or your `--port`) in your VPS provider's firewall or
   security group. Setup opens it on the server itself (ufw or iptables), but it
   can't reach the provider's firewall. A closed port there is the usual reason
   devices can't connect.
3. **Set up the server:** `wgt-ctl init --address 203.0.113.10 --name dengar`. It
   installs everything and runs setup over SSH. It asks for anything you leave out,
   then adds the server to your list ([Adding a server](#adding-a-server)).
4. **Add a device:** `wgt-ctl dengar client add phone` (any `wgt` command runs this
   way, on that server). This makes two configs: `phone` (out of the WireGuard
   Server) and `warp.phone` (out through WARP). It prints a QR code for each. Scan
   one or both in the WireGuard app; with both, you switch between them there.
5. **Check it:** `wgt-ctl dengar summary` (or `test`).

### Or on the server itself

For a single server, without your own machine in the loop: on a fresh server, as root (`sudo -i`):

```bash
apt-get update && apt-get install -y git python3
git clone https://github.com/cgmckeever/wireguard-tools.git /opt/wireguard-tools
/opt/wireguard-tools/bin/wgt setup --name myvpn     # from then on, just: wgt ...
```

Setup installs everything else it needs (WireGuard, iptables, curl, qrencode,
magic-wormhole, the WARP client) and links `/usr/local/sbin/wgt`. It asks a few
questions; Enter takes the default. The tools themselves need Python 3.8+.
Then follow steps 2, 4 and 5 above, as `wgt client add phone` and `wgt summary`.

### Conventions

- **`wgt`** runs as root on the server (`wgt help` lists everything).
  **`wgt-ctl`** runs on your own machine and drives your servers over SSH:
  `wgt-ctl <server> <any wgt command>`, plus setting up new servers, updates
  and backups. See [Fleet management](#fleet-management).
- Setup is safe to re-run, and files are backed up before they change (not
  `wg-tools.state`). `wgt` commands that change a server take **`--dry-run`**
  (show what would change, change nothing) and **`--yes`** (`-y`, skip the step-by-step prompts).
  Of `wgt-ctl`'s own commands only `number` and `all device rename` take `--dry-run`;
  `init -- --dry-run` passes it to setup, but still installs git, python3 and the checkout
  first, and a server that's already set up is adopted for real.
- **Scripts and AI agents (no terminal):** nothing waits on a prompt. With no
  terminal, `wgt setup` needs `--yes` and doesn't ask; run it with `--dry-run`
  first to see what it would change. From `wgt-ctl`, always name the server;
  `move`, `remove`, `forget` and `number <n>` also need `--yes`, `jump-add` needs `n` or
  `all` (and a file already named by its `# jump:` line), and `init` needs `--address`
  and `--name`.
- Private keys are never printed except inside a config's QR code.
- In this README, `dengar` and `boba` are example server names, and `<server>`
  stands for yours.

## Server management

Everything in this part runs on one server, logged in as root: `wgt …`.
[Fleet management](#fleet-management) then runs these same commands on all
your servers from your own machine.

### Set up a server

`wgt setup` is the command [On the server itself](#or-on-the-server-itself) ends with
(`wgt-ctl init` runs it for you). Re-run it any time to change settings.
`wgt setup --name dengar --dry-run` shows exactly what it would change, and changes nothing.

Every setting, setup's prompts and what setup does, step by step, are in the
[reference](docs/reference.md#settings).

#### Changing a setting

To change a setting, re-run setup with the new flag, e.g.
`wgt setup --port 51821`. A change that affects devices (`--name`,
`--endpoint`, `--port`, `--dns`, `--mtu`, `--subnet`, `--subnet6`) rewrites
their configs (renames the files for `--name`) and lists which to re-send
(`wgt client share` or `show --qr`); keys don't change.

**Use a hostname as the endpoint.** With an IP endpoint, a move to a new IP
rewrites every config, and each device needs its config again (same keys).
With `--endpoint vpn.example.com`, configs name the hostname, so after a move
you only point that DNS record at the new IP and devices need nothing. Switch
an existing server once with `wgt setup --endpoint vpn.example.com` (you re-send
every config this one time), or when moving it (`wgt restore <archive> --endpoint
...`, or `wgt-ctl <server> move -- --endpoint ...`).

Changing `--subnet` with configs present moves them: each keeps its host
number and keys (`--subnet 192.168.250.0/24` turns `10.4.5.5` into
`192.168.250.5`), and allowed-IPs entries naming the old subnet are updated.
Their configs are rewritten, so re-send them. The new subnet must be at least
as large as the old one.

### Devices and configs

#### Adding a device

`wgt client add <device>` makes the device's configs (see [Terms](#terms) for
the names). By default it makes the plain and the `warp.` config for each exit
you pick; when the server has jumps, it asks which exit(s), or take them with
`--exit`. Jumps are optional: until you add one ([Jumps](#jumps)), every config
exits from `host`, and `client add` doesn't ask.

```bash
wgt client add laptop                             # laptop, warp.laptop
wgt client add laptop --exit host,par-fr          # ...plus par-fr.laptop, warp.par-fr.laptop
wgt client add mac --exit par-fr --warp off       # only par-fr.mac (e.g. the Mac runs its own WARP)
wgt client add warp.par-fr.tablet                 # a full config name: exactly that one
```

| Flag | Does |
|---|---|
| `--exit host\|<jump>[,…]` | which exit(s): `host` (the WireGuard Server) or a jump's code; one pair of configs per exit |
| `--warp on\|off` | only the `warp.` config (`on`) or only the plain one (`off`); both by default |
| `--group <group,group>` | add the device to these [groups](#groups-who-can-reach-what); with none it starts isolated |
| `--allowed-ips "<cidrs>"` | this config's allowed IPs instead of the default (e.g. your subnets only, for a [split tunnel](#split-tunnels)) |
| `--qr` / `--no-qr` | force or skip the QR code (also on `rotate` and `show`) |

Each config is its own WireGuard peer with its own keypair, preshared key and
the next free address. Its file is
`/etc/wireguard/clients/<server>.<config>.conf`: the server's name goes in
front, so `warp.laptop` on boba is `boba.warp.laptop.conf` and files from
different servers don't collide. A `# exit:` line inside says where it goes in
words. Import the ones you want on the device and switch exits by switching
tunnels in the WireGuard app. The Android app only takes tunnel names up to 15
characters, so rename longer ones when importing there (`add` reminds you).

A config's name fixes its way out. To change it, rename the config; its keys
stay, so the device's tunnel keeps working:

```bash
wgt client rename warp.par-fr.tablet par-fr.tablet   # now without WARP, live
```

#### Getting a config onto a device

| How | Command | Best for |
|-----|---------|----------|
| QR code | printed by `add`/`rotate`; again with `show --qr` | phones (WireGuard app → scan) |
| Magic Wormhole | `share` | a device you can't reach with SSH |
| scp | `scp root@<server>:/etc/wireguard/clients/dengar.laptop.conf .` (`add` and `show` print the exact command) | your own machines |
| `wgt-ctl` | automatic: every config is copied to `~/wg-tunnels/devices/<device>/config/` ([Configs on your machine](#configs-on-your-machine)) | your own machines, with `wgt-ctl` |

`share` prints a one-time code (like `7-guitar-revenge-tidy`) and waits up to 10
minutes. The file is encrypted end to end; a wrong guess at the code ends the
transfer. The recipient needs magic-wormhole (`brew install magic-wormhole`,
`apt install magic-wormhole`, `pipx install magic-wormhole`), runs `wormhole
receive <code>` and imports the `.conf` into their WireGuard app.

QR codes are inline images in iTerm2 and WezTerm (`QR_WIDTH=24` to resize,
`QR_WIDTH=0` for text).

Both the QR code and the wormhole transfer carry the config's private key: send
them only to that device's owner.

#### Other client commands

These commands act on one config, not the whole device: `wgt client disable
phone` leaves `warp.phone` working. To cut off or remove a device, run the
command for each of its configs. To rename a device, use `wgt device rename`;
`wgt client rename laptop x` moves only that config, to a new device called `x`.

```bash
wgt client list                        # each config: device, exit, WARP, address, static address, last handshake, traffic, allowed IPs
wgt client list --watch                # the same, live: redrawn every 2s, q quits (wgt-ctl <server> client list --watch from your machine)
wgt client list --alert                # --watch, and an alert when a config connects (a handshake after 3 minutes without)
wgt client show laptop                 # config with keys redacted
wgt client show laptop --qr            # QR code again (phones: WireGuard app → scan)
wgt client share laptop                # send the config via magic-wormhole
wgt client rotate laptop               # new keys, same address; old config stops working (--allowed-ips to change those too)
wgt client disable laptop              # cut it off now; keys, config and address kept
wgt client enable laptop               # let it back in with the same config
wgt client disable --all               # every config cut off at once (the server and its jumps stay up)
wgt client enable --all                # just the ones --all turned off back in; one disabled on its own stays off
wgt client rename warp.tablet tablet   # one config, a new name; same keys and address
wgt client remove laptop
```

`--alert` rings the terminal's bell and asks for a desktop notification. Through
`wgt-ctl <server> client list --alert`, wgt-ctl shows that notification on your
own machine, whatever the terminal: macOS's Notification Center with a sound, or
`notify-send` on Linux. Run on the server itself, terminals that know the request
(iTerm2, kitty, WezTerm) show it; the rest just ring.

Each command takes a config name. Leave it out on `rotate`, `remove`,
`disable`, `enable`, `show` or `share` to pick from a numbered list (`wgt
client` alone is `list`). Changes apply live; other configs stay connected.

`list`'s LAST HANDSHAKE is the config's newest WireGuard handshake: a connected
device makes one about every two minutes. WireGuard forgets it when wg0 reloads
the peer (a restart, `disable`/`enable`), so the device watchdog keeps the
newest in `/etc/wireguard/clients.handshakes`; `never` means no handshake since
that file began.

`list` shows each config's EXIT (`host:Atlanta`, the server's
[location](docs/reference.md#settings), or `jump:Paris, France (Proton)`) and WARP (on/off). In a
terminal it then asks for a config number and shows its actions as a numbered
menu (show, QR, share, rotate, disable/enable, rename, remove). It runs the one
you choose and exits; Enter at either prompt exits without doing anything. With
`--yes` or when piped, `list` only prints the table (`--tsv` prints
tab-separated rows instead).

`disable` removes the config's peer from the running `wg0` and leaves it out of
`wg0.conf`, so it stays off across restarts; `list` shows it as `disabled`.
Nothing on the device changes: its tunnel just gets no handshake (with a
full-tunnel config, no internet until its tunnel is switched off). `enable`
puts it back; the same config works, nothing to re-send.

#### Static device addresses

A config's address belongs to that config, so a device's address changes when
it switches configs. A **static address** doesn't: each server has a number S
and its own device network, `10.9.S.0/24`; each device has a number, and
`10.9.S.<number>` reaches it from WireGuard Server S, and from other devices on
that server in the same [group](#groups-who-can-reach-what), whichever of its
configs is on. Server S itself is `10.9.S.1`.

These addresses work within one WireGuard Server: a device connected to dengar
can't reach one connected to boba. A device's number is the same on every
server, so it's `10.9.1.12` on server 1 and `10.9.2.12` on server 2: the address
says which server you're going through, and there's one number to remember.

```bash
ssh 10.9.1.1                           # from a device in the server group: server 1, the one it's connected to
ssh 10.9.1.4                           # from server 1 or a device on it sharing a group: the device numbered 4 (it must be running sshd)
wgt device list                        # each device, its static address and groups (--tsv for scripts)
wgt device set laptop 42               # give it this number, 2-254 (none given: the next free one)
wgt device rename laptop work-laptop   # every config of it, and its number; keys and addresses stay
                                       # (--force finishes one that stopped half way)
```

A number change applies at once and needs no new config, but anything
pointing at the old address must change. With several servers, use `wgt-ctl`
instead: see [Static addresses across
servers](#static-addresses-across-servers).

`wgt client add` gives a new device its number, and removing its last config
frees it on that server. A device added with `wgt` directly gets a number
counting down from 254 (128-254), without knowing about your other servers; one
added through `wgt-ctl` counts up from 2 (2-127), the same on every server.
Devices added before static addresses existed have no number yet: `wgt setup`
lists them, and `wgt device set <device>` or `wgt-ctl devices sync` gives them
one. No config needs re-sending.

Every 10s, a background timer (the device watchdog) points each static address
at the config with the newest handshake in the last 180s. Good to know:

- **Devices reach each other only through static addresses.** Traffic between
  devices by config address, or over IPv6, is refused.
- **A device that's off isn't reachable.** With no handshake in 180s, connections
  to its address fail at once with "unreachable"; they aren't sent through its
  last config or out to the internet.
- **Switching exits moves new connections only.** The static address follows
  within 20s, since that takes the server seeing a new handshake. A connection
  already open stays on the old config until it times out, so reconnect (SSH, for
  example).
- **The other side sees a static address too.** A connection through a static
  address appears to come from the sender's static address, or from
  `10.9.S.1` if the server made it, so firewall rules on a device can rely on it:
  allow `10.9.0.0/16` to allow your devices through any of your servers.
- **IPv4 only.**
- **Split tunnels:** a config with a narrower `--allowed-ips` must also allow
  its server's device network, `10.9.S.0/24` (its `# device-network:` line), or
  `10.9.0.0/16` ([Split tunnels](#split-tunnels)).
- **The networks are kept clear.** A server's subnet can't overlap any of
  `10.9.0.0/16` (setup refuses one that does: a server's number can change), and a
  device on a LAN using its server's range will clash.
- **SSH host keys:** each server answers at its own `10.9.S.1`, so a device that
  switches servers reaches a different address, not the same one with a new key.

#### Server numbers

A server's number S (1-254) picks its device network, `10.9.S.0/24`. Give each of
your servers its own.

- **With `wgt-ctl`,** `wgt-ctl init` gives a new server the next number,
  counting up from 1, and `wgt-ctl SERVER number` gives one to a server that has
  none (see [Server numbers across servers](#server-numbers-across-servers)).
- **With `wgt` alone,** the first `wgt setup` asks, suggesting 254 (`wgt` alone
  counts down, as it does for devices, so it rarely meets `wgt-ctl`'s numbers);
  `wgt setup --server-number N` sets it unattended. Unattended without it, the
  server has no number.
- **`wgt number`** shows it; `wgt number N` gives or changes it. A change is
  a clean switch: wg0 restarts on the new network, the old one is gone at once,
  and every config's `# device-network:` line is rewritten. The configs keep their
  keys and addresses, but re-send them (`wgt client share`, `show --qr`, or
  `wgt-ctl SERVER sync`) so devices and routers learn the new network: `wgt test`
  and `wgt summary` list the ones still to re-send (handed one out another way, such
  as scp? `wgt client sent <config>` takes it off the list). Setup never changes a number.
- **No number:** the server works as before, but with no static addresses (no
  `10.9.S.1`, nothing forwarded by device number). Groups still apply. `wgt test`
  warns, naming how to give it one.
- **A server set up before numbers** has none saved, and keeps running on
  `10.9.8.0/24` until it's given one (`wgt test` warns). An update changes
  nothing there. Give each such server its number one at a time: `wgt-ctl SERVER
  number`, then re-send its configs.
- **Backups** carry the number: a restore brings the server back on its own
  network. A backup made before numbers can't be restored by this version: the
  refusal names the commit whose tools restore it.

#### Groups: who can reach what

Every device starts with no groups, which means isolated: it has the internet but
can't reach other devices or the server's tunnel addresses. Groups open up the
rest. **Two devices can talk if they share a group**, and the special group **`server`** lets a device
reach the server only: being in `server` doesn't let devices reach each other.

```bash
wgt device group laptop home,server    # add it to groups
wgt device ungroup laptop home         # remove it from one
wgt device ungroup laptop              # remove it from all: isolated again
wgt device group                       # every device and its groups
wgt client add nas --group home        # or when adding it
```

| A device in | Can reach |
|---|---|
| no groups | the internet |
| `server` | the internet and the server |
| `home` | the internet and others in `home` |
| `home,server` | the internet, others in `home`, and the server |
| `home,work` | the internet, and others in `home` or `work`; those two sets still can't reach each other |

Changes apply at once and need no new config. Removing a shared group cuts open
connections between those devices; a connection already open to the server stays
until it ends. If a firewall change fails, the command warns and the watchdog keeps
retrying.

Restarting `wg0` empties these firewall rules. Setup puts them back at once; after
any other restart or a reboot, devices can't reach each other or the server's
tunnel addresses until the device watchdog's next run (10s, or 20s after boot).
Internet traffic isn't affected.

- **Internet, jumps and WARP aren't affected.** Groups only cover traffic to other
  devices and to the server.
- **The server can always start a connection** to a device, and the device can
  answer it.
- **`server` covers the server's tunnel addresses** (`10.9.S.1`, and the first
  address of its subnet, IPv4 and IPv6).
- **Groups don't guard the server's other addresses.** Anything listening on them,
  like SSH on its public IP, stays reachable from any device, even if your provider's
  firewall would block it from the internet. So keep SSH keys on it.
- **Groups are per server.** Unlike numbers, `wgt-ctl` doesn't keep them the same
  across servers, so set them on each one: `wgt-ctl boba device group laptop home`.

#### Bring your own WARP

Instead of the WireGuard Server's WARP, a device can run its own: it connects
with a plain config, then runs WARP inside that tunnel. Sites still see a
Cloudflare IP near the WireGuard Server (or the jump), but the WARP account is
the device's, and the WireGuard Server only ever sees encrypted WARP traffic.

Such a device needs only plain configs, so add it with `--warp off`
(`wgt client add mac --warp off`). On a Mac,
[wireguard-tunnels](https://github.com/cgmckeever/wireguard-tunnels) sets this
up as its "warped" tunnels: WireGuard tunnels where WARP starts locally on the Mac.

### Jumps

A jump is another server that configs can leave through instead of
the WireGuard Server: a VPN provider's server in a city you pick, or a server of your own.
Any single-peer WireGuard config can be one; Proton VPN's are the examples below.
Each jump has a short code such as `par-fr`. A `par-fr.<device>` config leaves through
the jump, and sites see the jump's IP. A `warp.par-fr.<device>` config runs a WARP tunnel
inside the jump tunnel, so Cloudflare places it near the jump. Sites then see a Cloudflare
IP there (fewer CAPTCHAs and blocks than a VPN's own IPs), and the jump sees only
encrypted WARP traffic.

```
warp.par-fr.phone: phone -> wg0 (the WireGuard Server) -> wx-par-fr (WARP) -> inside px-par-fr (jump, Paris) -> Cloudflare, Paris
par-fr.phone:      phone -> wg0 (the WireGuard Server) -> px-par-fr (jump, Paris) -> sites
```

(`px-`/`wx-<code>` are the server's interfaces for the jump and its WARP; see
[How it works](#how-it-works).)

**Adding a jump, in short:** 1. get a jump file (Proton VPN, below); 2. copy it to the
server; 3. `wgt jump add <code> <file> --label "<place>"`; 4. give devices
configs through it: `wgt client add <device> --exit <code>`.

**The jump file.** Any WireGuard file with one peer and an IPv4 address works:
it's the client side of the jump, since the WireGuard Server connects to the jump as a
client. A jump file holds one WireGuard key, and a key can only be connected from
one place, so use each file on only one of your servers.

**Proton VPN** is a good source of jumps in many cities. At
account.protonvpn.com: Downloads -> WireGuard configuration; platform Linux;
NetShield off; Moderate NAT, NAT-PMP and VPN Accelerator off; pick a server in
the city; Create; download (one per server per city).

**Add the jump** on the server, giving it a code (2-6 of a-z, 0-9 and `-`,
starting with a letter, not ending in `-`, and not `host`, `warp` or `all`), a
`--label`, where it leaves (the place), and a `--provider`, whose network that is
(a server can have up to 20 jumps):

```bash
scp paris.conf root@<server>:                     # from your machine, first
wgt jump add par-fr paris.conf --label "Paris, France"
wgt jump add par-fr - --label "Paris, France" < paris.conf    # or read it from stdin
rm paris.conf                                     # it holds the jump's key
```

**Where and whose: the place and the provider**, kept apart and shown together as
`Paris, France (Proton)`. The provider is one word (a letter or digit first, then
letters, digits, `.`, `_` or `-`; `-` for none): `--provider` gives it, and without it
`jump add` keeps the jump's own or reads the file (Proton's files say Proton,
`nord.sh`'s say Nord); a tunnel-puck jump's is `puck` (`Home (puck)`, `Home, LAN only
(puck)`). The code comes from the place (`par-fr`). What people see of the jump:
client lists and the exit menu, `wgt jump list`, each config's `# exit:` line (`#
exit: par-fr = Paris, France (Proton) (jump -> Cloudflare WARP)`), and an OpenWrt
router's path for that tunnel (`LAN → boba → Paris, France (Proton, par-fr) → WARP`,
in `wrt-ctl status` and LuCI's WireGuard Routing page). A server set up before
providers reads its one-piece labels as provider and place (`Proton Paris, France`
or `… (Nord us12)`: that word is the provider; any other label is the place), and
its next `setup` (or the first `jump add`, `label`, `routes` or `remove`, whichever comes
first) writes `exits.db`, every jump's configs' `# exit:` lines and the stored copies that
way, with a line in the history. A staged file's `# jump:` line from before providers is
refused by `jump-add`, naming the file (`nord.sh` rewrites its own on its next run).

`jump add` registers a separate WARP account for the jump, wires its routing
into `wg0` live (devices stay connected), and checks the result:
`jump 'par-fr' works: ip=104.28.x.x colo=CDG loc=FR warp=on` (`colo` is
Cloudflare's data centre: CDG is Paris). Adding the same code again replaces
its jump file. `jump add` makes no device configs: add those with
`wgt client add <device> --exit par-fr`.

**To change a label** later, `wgt jump label`: the place, the provider or both. The
jump itself doesn't change (no restart), and its configs' `# exit:` lines are
rewritten; through `wgt-ctl` they're delivered to your machine, and `wrt-ctl <router>
sync` takes them to a router:

```bash
wgt jump label par-fr "Paris, France" --provider Proton
wgt jump label par-fr --provider -                # no provider: the place alone
```

The other jump commands:

```bash
wgt jump list              # jumps: state (up; up, no WARP; partly up; idle), configs, endpoint
wgt jump test              # bring each one up and check it (up to 25s each for its WARP)
wgt jump test par-fr       # that one alone
wgt jump remove par-fr     # refused while configs use it (no code: pick from a list)
```

**On demand.** A jump is only up while one of its configs is connected, so an
idle jump holds no connection. A device switching to an idle jump's config waits
for it to come up the first time: the watchdog checks every 10 seconds, and a
`warp.` config then waits a few seconds more for the jump's WARP. While a jump
is down, or broken, its configs are blocked, never sent out another way.

**Routes-only jumps.** A jump can instead carry only chosen IPv4 subnets, a
friend's home LAN say, reached through a server or puck there: its configs keep
their internet from the WireGuard Server, and only traffic to those subnets
takes the jump.

```bash
wgt jump add pat pat.conf --label "Pat's house" --routes 10.20.30.0/24   # a new routes-only jump
wgt jump routes pat                                    # its routes: 10.20.30.0/24 (or none)
wgt jump routes pat 10.20.30.0/24,192.168.7.0/24       # change them, live
wgt jump routes pat none                               # a normal jump again
```

Its configs are `pat.<device>`, WARP off only (`client add --exit pat` makes
just that one; `warp.pat.<device>` is refused, and a jump with `warp.` configs
can't become routes-only). Their IPv4 to the subnets goes through the jump; the rest,
IPv6 included, leaves from the server's IP like a plain host config. While the jump
is down, those subnets are blocked (fail closed) and the internet still works.
The routes are IPv4 networks (`10.20.30.0/24`, not `10.20.30.1/24`), not
`0.0.0.0/0`, and clear of the server's subnet and `10.9.0.0/16`. Its WARP is never
started, and `jump test` checks the jump's handshake without tracing the internet
through it. `jump list` shows them after its name: `Pat's house (routes 10.20.30.0/24)`.

### Split tunnels

A config's `AllowedIPs` is what the device sends into the tunnel. By default it's
everything (`0.0.0.0/0, ::/0`): the device's internet leaves from the server (or its
jump). A **split tunnel** lists only some networks: those go through the tunnel, and
everything else, the internet included, leaves from wherever the device is. It's for a
device that only needs to reach something through the tunnel (your home LAN, a puck's
LAN) and is better off with its local internet: quicker, without the round trip to the
server. The trade: the local network (a hotel's, say) sees the device's internet traffic
(still encrypted where the sites use HTTPS), and sites see the local address, not the
server's.

Every way to set one, on the server (`wgt …`) or from your machine (`wgt-ctl <server> …`,
`wrt-ctl`, `tpk-ctl`):

| For | How |
|---|---|
| a new config | `wgt client add <device> --allowed-ips "<cidrs>"` (with `--exit`, `--warp` as usual) |
| an existing config | `wgt client rotate <config> --allowed-ips "<cidrs>"`: new keys, so the old file stops working; re-send it (`wgt-ctl` delivers the new copy to `~/wg-tunnels`) |
| every new config on a server | `wgt setup --allowed-ips "<cidrs>"`: the server's default (`CLIENT_ALLOWED_IPS`); configs that exist keep their own |
| an OpenWrt router (wrt-ctl) | New config: `wrt-ctl <router> add <server> --exit <jump> --allowed-ips "<cidrs>"`. Existing config: `rotate` as above, then `wrt-ctl <router> sync`. Then put it in use with `wrt-ctl <router> use <tunnel>` (or the page's **Start**). The router's kill switch is held off while a split tunnel is in use ([OpenWrt: split tunnels](appliances/routers/openwrt/README.md#split-tunnels)) |
| a puck's LAN (tunnel-puck) | `tpk-ctl client <device> --puck --allowed-ips "<cidrs>"` (or `--lan`) for a new one; an existing one with `rotate` as above ([Tunnel Puck: the puck's own LAN](appliances/tunnel-puck/README.md#the-pucks-own-lan)) |
| a device only | edit `AllowedIPs` in the WireGuard app. The server doesn't know: a re-sent or rotated config has the server's list again |

A config keeps its own list: `list` shows it (ALLOWED IPS), `rotate` without
`--allowed-ips` and `setup` keep it, and only `rotate --allowed-ips` changes it. The
server's side doesn't change: its peer for the config allows only the config's own
address, whatever the config sends.

What to list, comma-separated:

- **What the tunnel is for.** A jump's routes (`wgt jump list`: a LAN-only or puck-LAN
  jump's /24, like `192.168.101.0/24`), your server's subnet (`WG_SUBNET`) to reach the
  server itself (a device in its `server` [group](#groups-who-can-reach-what)), or your
  own networks.
- **The server's device network** (`10.9.S.0/24`, its configs' `# device-network:` line;
  `10.9.0.0/16` covers every server's), to keep reaching other devices by their
  [static addresses](#static-device-addresses) and to be reached by them.
- **IPv6:** without `::/0` (or your IPv6 subnet) the device's IPv6 leaves directly, if
  the local network has any. Many hotels' have none: then the device has no IPv6 to the
  internet and uses IPv4.
- **DNS:** the config's `DNS` (`WG_DNS`, `1.1.1.1` by default) goes through the tunnel
  only if it's in the list; otherwise it's asked over the local network, which can see
  the names asked. On a router, listing it isn't enough: the router also has the uplink's
  DNS server and mostly asks whichever answers faster, the local one
  ([OpenWrt: Split Tunnels](appliances/routers/openwrt/README.md#split-tunnels)).

Going back to full: `wgt client rotate <config> --allowed-ips "0.0.0.0/0, ::/0"` (and,
on a router, `sync`). A router can also keep both, a split config and a full one, and
switch between them: its kill switch follows.

Example: `mcnugget` is an OpenWrt travel router ([OpenWrt](appliances/routers/openwrt/README.md)),
and `frui-p` is a tunnel-puck's jump into the puck's own LAN
([Tunnel Puck](appliances/tunnel-puck/README.md#the-pucks-own-lan)). The router should reach
that LAN through dengar but use the hotel's internet for everything else:

```bash
bin/wgt-ctl dengar client rotate frui-p.mcnugget --allowed-ips "192.168.101.0/24, 10.9.1.0/24"   # dengar is server 1
bin/wrt-ctl mcnugget sync              # the router takes the new config
bin/wrt-ctl mcnugget add dengar --warp off   # and a full one beside it, to switch to
bin/wrt-ctl mcnugget use wg_dengar_fruip   # split: the puck's LAN through dengar, the rest from the hotel
bin/wrt-ctl mcnugget use wg_dengar         # full: everything through dengar, kill switch back on
```

### Check, back up, restore, clean up

```bash
wgt test              # PASS/FAIL checks; non-zero exit on any FAIL
wgt tunnel test       # every way out (each exit, with and without WARP), traced through Cloudflare
wgt summary           # at a glance: one line per fact, says what is wrong
wgt status            # settings (and any not running yet), interfaces, configs, routes, rules
wgt log [N]           # its changes, the watchdogs and the tunnels: last lines, then follows (Ctrl-C stops; --no-follow just prints)
wgt history [N]       # every change made here, when and by whom (--all: everything kept; -f: then follows)
wgt history --step    # walk back through it, newest first, one entry per key (also wgt log --step)
wgt backup            # /var/backups/wireguard-tools/wireguard-tools.<host>.<date>.tar.gz
wgt restore <archive> # set this server up from a backup
wgt rollback          # stop everything, remove all rules, restore original files and the hostname
wgt rollback --purge  # ...and delete keys, configs, WARP accounts and jumps (backup archives stay)
```

`test` checks WARP (up, handshaking, and actually used by `warp.` configs but
not by the server itself), every routing, NAT and firewall rule (each exactly
once), the static addresses, that `wg0` runs the server key configs name, that
every config's jump exists, the services and watchdogs, and each jump's routing,
plus its handshakes and a trace through it with and without WARP if it's up.

Backups go in `/var/backups/wireguard-tools/` (mode 700, outside the checkout,
so re-cloning the tools keeps them); `backup <dir>` writes elsewhere. Each
`backup` also prunes old archives and file copies. A backup holds private keys
(it's created mode 600); keep it somewhere safe.

`rollback --purge` also removes the `wgt` link (afterwards use
`/opt/wireguard-tools/bin/wgt`), and leaves the packages, `/usr/local/bin/wgcf`, the
checkout and the archives, which still hold every private key: `rm -rf
/var/backups/wireguard-tools` when you no longer need them, or use `wgt-ctl
<server> remove`.

Restoring by hand, without `wgt-ctl`: [the reference](docs/reference.md#restoring-from-a-backup-by-hand).

### History: what changed, when, and who did it

Every change wgt makes, by hand, through `wgt-ctl` or by a watchdog, is one
line in `/var/log/wireguard-tools.log`: the time (UTC), what changed, and in
brackets the command and where it came from: the SSH client's address (which is
how `wgt-ctl`'s commands show up) and the sudo user, if any.

```
2026-11-23T13:20:37Z wg-tools: wgt: Add config 'tablet' at 10.77.1.4 (host:Buffalo, no WARP)  [wgt client add tablet --no-qr --yes; ssh from 203.0.113.5]
2026-11-24T02:11:09Z wg-tools-exit-watchdog: jump par-fr: a client is active; brought up  [wgt watchdog exits]
```

```bash
wgt history                 # the last 40 lines
wgt history 200             # the last 200
wgt history --all           # everything kept
wgt history -f              # the last 40, then each new one as it happens (Ctrl-C stops)
wgt history --step          # review: walk back through it, entry by entry (below)
wgt-ctl dengar history      # from your machine (or wgt-ctl all history)
wgt-ctl dengar history -f   # -f and --step work from your machine too, one server at a time
```

**Stepping back** (`--step`, for `wgt history` and `wgt log`) fills the
terminal: the entries one per row with the current one highlighted, and under
them the current one in full. It opens at the newest.

| key | does |
|---|---|
| `k`, Enter, space, Up | one entry older |
| `j`, Down | one entry newer |
| `u` / `d` (or PgUp / PgDn) | half a screen older / newer |
| `g` / `G` | the oldest / the newest |
| `/text` Enter | the next older entry containing `text` (case ignored); `n` again, `N` the other way |
| `q` (or Esc, Ctrl-C) | quit, leaving the terminal as it was |

`--step` walks the whole history (`wgt history --step 200`: only the last 200)
and the last 1000 lines of `wgt log` (`wgt log --step 5000` for more). It needs
a terminal, so it isn't for `wgt-ctl all`.

**Kept for a year by default.** logrotate starts a new file each month and keeps
`HISTORY_MONTHS` old ones (compressed; `setup --history-months <n>`, 1 to 120,
saved like the other settings), so `--all` reaches back that many months plus
the current one. The journal (`wgt log`) has the same lines and more, but
journald keeps only as much as fits its share of the disk, and on a public
server ssh login attempts fill that within weeks or months; the history file
isn't shared with anything.

- **Rotation** is set by `wgt setup` (`/etc/logrotate.d/wireguard-tools`). Until
  a server's next setup it isn't rotated, and `wgt history` says so.
- **Backups carry it,** rotated months included, and `restore` (so `wgt-ctl
  move`) puts the old server's lines first, then the new one's: one history
  across the move.
- **Mode 600,** root only: it names addresses. Nothing secret goes in it (no
  keys; commands never carry them).
- **`rollback` keeps it** (even `--purge`: it's a record, not configuration);
  `wgt-ctl <server> remove` deletes it with the rest.
- A dry run writes nothing to it, and a full disk or missing `/var/log` never
  stops a change: the line is just lost.

### Rotate WARP accounts

Rotate when WARP connections stop working, or when you want a new account for
security. A server's WARP account is made at setup and each jump's at `jump add`;
rotating registers a fresh one:

```bash
wgt warp rotate            # this server's own WARP (or: host)
wgt warp rotate par-fr     # a jump's WARP
wgt warp rotate all        # this server's and every jump's
```

The new account is registered first, so if Cloudflare refuses, that account
doesn't change (with `all`, the run stops there, and ones already rotated stay
rotated). Then it replaces the old one (backed up like any changed file), the
WARP tunnel restarts, and a trace checks traffic still leaves through WARP. Device
configs don't change, so there's nothing to re-send.

- **This server's WARP:** `warp.` configs pause for a few seconds. Plain configs
  aren't affected.
- **A jump's WARP:** the whole jump goes down, so both its `warp.` and plain
  configs stop until the watchdog brings it back.

If the trace fails, the new account stays and the command exits non-zero. To undo,
restore the backed-up wgcf files ([Files](docs/reference.md#files)), then run `wgt setup`. A server
that needed [Register WARP on another machine](TROUBLESHOOTING.md#register-warp-on-another-machine)
will probably be refused here too.

## Fleet management

`wgt-ctl` runs on your own machine and drives every server over SSH. Any `wgt` command
from [Server management](#server-management) runs as `wgt-ctl <server> <command>`. It
also has commands of its own: adding, moving and updating servers, fetching backups,
and copying configs to your machine.

### Your servers

`wgt-ctl` runs on your own machine (macOS or Linux, Python 3.8+) and drives the
servers over SSH. Clone this repository there too
(`git clone https://github.com/cgmckeever/wireguard-tools.git ~/wireguard-tools`),
then put its `bin/` on your PATH, or `alias wgt-ctl=~/wireguard-tools/bin/wgt-ctl`.
It needs SSH as root to each server, with your key (`init` can set that up).

Everything it keeps lives in `~/wg-tunnels` (or `$WG_CONFIG_HOME`, an absolute path),
the folder it shares with [wireguard-tunnels](https://github.com/cgmckeever/wireguard-tunnels),
and nothing in your clone:

```
~/wg-tunnels/
  devices/<device>/config/   every config, as the servers issued it
  devices/README-tools.md    what wireguard-tools keeps there (fleet/ has one too)
  fleet/
    servers/dengar/
      login        root@203.0.113.10   (the SSH login, then the checkout if not /opt/wireguard-tools)
      backups/     archives fetched by backup and move
      carriers/    jump files (wireguard-tunnels calls them carriers) waiting to be pushed
    appliances/glmini1/     one box you own and place
      README.md    your notes, and what the tools note (model, OS, roles, when it was set up and updated)
      wifi.conf    its Wi-Fi, whatever its roles
      ap.conf      OpenWrt: the Wi-Fi it broadcasts (its access points)
      puck/        tunnel-puck's settings: it's a puck (puck.conf, gateways/)
      router/      wrt-ctl's settings: it routes its LAN through WireGuard (router.conf, backups/)
      log/         wrt-ctl log: its log as fetched, the newest LOG_KEEP (10)
    device-list.json each device's static number, across servers
    server-list.json each server's number (its device network), never given twice
    pucknet.json     pucknet's secret (never leaves here: back it up) and each box's slot
```

A server is listed when its folder has a `login` file, in name order (the
numbers `wgt-ctl list` shows follow it); `wgt-ctl init` writes it, also for a
server that's already set up.

`wgt-ctl` only talks to hosts already in `known_hosts`; only `init` and `move --to`
ask about a new key. For a `login` file you write by hand, or a rebuilt machine at the same
address, run `ssh root@<address>` once first (`ssh-keygen -R <address>` if the key
changed). Root login must be allowed, which many cloud images don't do by default,
and `--user` must name a root login. The archives in `backups/` hold private
keys, like the configs.

### Adding a server

`wgt-ctl init` does the [Quick start](#quick-start) install over SSH. It logs in
as root and, on first contact, shows the server's host key for you to check
against your provider's console. If only a password works it offers
`ssh-copy-id`. It then installs git and Python 3 if they're missing, clones the
same repository your local checkout came from (its `origin`) and runs
`wgt setup --name <name>` with its usual prompts; anything after `--` is passed
to setup. The server is added to the list only once setup finishes; if it
stops part-way, fix the cause and run the same `init` again. A server where setup
already finished is adopted under its saved name instead.

When you already have servers, its subnet question offers the next free subnet in
order (`10.200.200.0/24`, `10.200.201.0/24`, ...) that none of the reachable ones
uses, so your servers' subnets don't overlap as long as all of them are reachable.
Your first server (or one added while none answers) gets a random one, as `wgt setup`
alone does.

### Commands

**A menu:** run `wgt-ctl` with no arguments at a terminal. Pick a server (or all), then
a topic, then what to do, each a short numbered list on a clean screen (`b` goes back, `q`
quits; `s` at the topics picks another server); picking a config asks that server for its list. Each
choice shows the command it stands for, so you can type it next time. Piped or in a
script, `wgt-ctl` with no arguments lists the servers as before (`wgt-ctl list` always does).
`wgt-ctl menu` opens it on purpose (it needs a terminal); `WGT_NO_MENU=1` keeps the
no-argument run out of it.

Most commands have the shape **`wgt-ctl SERVER COMMAND [arguments]`**.
`SERVER` is a server's name, its number in the list, or `all`.
A few commands aren't about one server and take no `SERVER` (last group below).

**One server: `wgt-ctl SERVER COMMAND`.** Any `wgt` command but `gateway` (tpk-ctl's) runs on that server,
exactly as if you'd typed it there (flags too: `wgt-ctl boba setup --dry-run`), except
`backup` and `number`, which are wgt-ctl's own (below: no `backup <dir>`, no `number --tsv`):

```bash
wgt-ctl boba summary                   # wgt summary on boba (likewise status, test, log, setup, ...)
wgt-ctl boba client add phone --exit par-fr
wgt-ctl boba client                    # boba's client list and action menu
wgt-ctl boba jump list
```

and these run from your machine, against that server:

```bash
wgt-ctl boba pull                      # git pull its checkout (fast-forward only)
wgt-ctl boba backup                    # wgt backup there, fetched to ~/wg-tunnels/fleet/servers/boba/backups/
wgt-ctl boba jump-add                  # push a jump file from ~/wg-tunnels/fleet/servers/boba/carriers/ as a jump
wgt-ctl boba sync                      # copy its client configs to ~/wg-tunnels/devices/<device>/config/
wgt-ctl boba ssh                       # log in (or: ssh <command>)
wgt-ctl boba branch some-branch        # switch its checkout
wgt-ctl boba forget                    # drop it from the list (its login file); the server is untouched
wgt-ctl boba remove                    # tear it down: rollback --purge, delete its checkout,
                                       #   wgcf, backup archives and history, then forget it (asks for its name)
wgt-ctl boba move [--to <address>]     # rebuild it from its backup, elsewhere or in place (also --user, --branch; below)
wgt-ctl boba number [<n>]              # its server number: the one recorded for it (or its own, if free), else the
                                       #   next free one; <n> sets or changes it. One server at a time, never all
```

**Every server: `wgt-ctl all COMMAND`.** Runs on each server in turn; one
failing doesn't stop the rest. Takes any `wgt` command but `number` and those that
follow or watch (`--watch`, `--alert`, `--step`, `-f`: one server at a time), plus `pull`,
`backup`, `branch` and `sync`:

```bash
wgt-ctl all test
wgt-ctl all warp rotate all            # new WARP accounts everywhere
wgt-ctl all pull
wgt-ctl all backup
wgt-ctl all device rename phone pixel  # a whole device, on every server that has it
```

`all device rename` (or `all client rename`, the same thing) takes device names and
renames nothing unless every server answers; with `--force` it goes ahead, and
running it again later finishes the servers it missed. It refuses a new name that's
already another device.

**No server.** Overviews of every server, and adding a new one:

```bash
wgt-ctl list                           # the servers: branch@commit (or unreachable), number, jump files in carriers/
wgt-ctl summary                        # every server at a glance (wgt summary on each, one block each)
wgt-ctl clients                        # every config on every server: device, exit, static address, last handshake, traffic
wgt-ctl devices                        # each device's number and servers, with warnings (below)
wgt-ctl devices sync                   # give numbers to devices with none, the same on every server; doesn't correct mismatches
wgt-ctl devices fix phone 12           # set a device's number (2-254) on every server that has it; also the fix for a mismatch
wgt-ctl devices forget old-phone       # delete a removed device's line, so its number can be set again
wgt-ctl init                           # new server: asks address + name, installs, runs setup, adds it
wgt-ctl init --address 1.2.3.4 --name lando --user root --branch main -- --port 51821
```

Leave `SERVER` out of a server command (`wgt-ctl status`) to pick one from the
list; `wgt-ctl summary` with no server is the overview of all of them.
`wgt-ctl device ...` and `wgt-ctl client ...` (singular) are the `wgt` commands,
so they pick a server first. Because
these words come first, a server can't be named `init`, `clients`, `devices`,
`summary`, `all`, `help`, `list`, `menu` or any command's name; a name is up to 32 of `A-Za-z0-9_-`, starting
with a letter.

### Static addresses across servers

`wgt-ctl SERVER client add <device>` (or `all`) checks the other servers first,
so a device gets the same [static address](#static-device-addresses) everywhere.
`wgt-ctl` keeps the numbers in `~/wg-tunnels/fleet/device-list.json`, refreshed
whenever it reads the servers, so a device still gets the right one when a server
is unreachable.

`wgt-ctl devices` warns about:

| Warning | Fix |
|---|---|
| two devices claim the same number | `wgt-ctl devices fix <device> <another number>` |
| a device has no number on a server | `wgt-ctl devices sync` |
| a server's number differs from `fleet/device-list.json`, such as after `wgt device set` there | `wgt-ctl devices fix <device> <number>` |

A device that's gone from every server keeps its entry, with the date in `removed`,
and `wgt-ctl` doesn't hand its number out again, so an old SSH config can't reach
a new machine by accident. Adding the device through `wgt-ctl` brings the number
back. New numbers always go above the highest on the list, so `devices forget` on
a number in the middle only frees it for `devices fix`. A `wgt client add` run
directly on a server uses its own range and can reuse a freed number there.

### Server numbers across servers

`wgt-ctl` keeps each server's [number](#server-numbers) in
`~/wg-tunnels/fleet/server-list.json`. `wgt-ctl init` gives a new server the next
one, counting up from 1 (the lowest no server has or had, so a server numbered on its
own, which `wgt` counts down from 254, never ends the count), and `wgt-ctl SERVER number`
gives one to a server that has none (or `wgt-ctl SERVER number N`, any not taken).
A number is never given twice: a removed server's and a server's earlier ones stay
taken. `wgt-ctl` refuses a 255th. It numbers one server at a time: `wgt-ctl all
number` is refused, as a switch means re-sending that server's configs. So is
`--server-number` in any command it passes on (`wgt-ctl all setup --server-number 5`
would number every unnumbered server 5, and the fleet file wouldn't know):
`wgt-ctl SERVER number N` does it, recorded, as does `wgt-ctl init -- --server-number N`
for a new server (checked against the fleet first). `wgt setup --server-number N` on
the server itself still works.

`wgt-ctl list` reads each server's number and says what doesn't line up:

| Note | Fix |
|---|---|
| a server numbered with `wgt` alone, its number free | adopted into the list, nothing to do |
| a server's number is another's in the list | `wgt-ctl SERVER number` (the next free one) |
| a server's number differs from the list | `wgt-ctl SERVER number <the list's>`, or `<its own>` to keep it |
| a server has no number, or was set up before numbers (on 8) | `wgt-ctl SERVER number` |

A server set up before numbers isn't counted as number 8: it gets its own like any
other.

### Configs on your machine

`wgt-ctl` copies every client config into `~/wg-tunnels/devices/<device>/config/`
([Your servers](#your-servers)), creating folders owner-only; wireguard-tunnels
isn't needed. Besides its own `fleet/`, it uses two kinds of folder there and
leaves the rest alone:

| Folder | What |
|---|---|
| `fleet/servers/<server>/carriers/` | jump files for that server ([below](#adding-jumps-from-your-machine)) |
| `devices/<device>/config/` | that device's client configs, copied from each server |

`wgt-ctl` doesn't make jump files (it only adds the `# jump:` line that names
each); whatever makes them, you or wireguard-tunnels, puts them in
`fleet/servers/<server>/carriers/`. `init` and `sync` make that folder, even
empty, and wireguard-tunnels offers the servers that have a `login`. `remove`
deletes `fleet/servers/<server>/` once its `login` is gone, unless backups or
jump files are still in it (those stay), and leaves its client configs in
`devices/`: delete those by hand.

**Client configs follow the server.** `wgt-ctl` copies a server's client configs
into `devices/<device>/config/` after any command through it that can change them:
`client add`, `rotate`, `rename` and `remove`; the `client` list and its action
menu; `device rename` (on one server or `all`); `jump add`, `jump label` and
`jump-add` (a jump's place and provider are in its configs); `jump routes <code>
<cidrs>` (their `# exit:` line); `jump remove` (on a server from before providers,
the first jump command rewrites every jump's `# exit:` line);
`number` (their `# device-network:` line); and `setup`, `restore`, `init` and `move`, which
rewrite every config. `wgt-ctl <server> sync` (or `all sync`) does it on demand:
after a copy that failed or was interrupted, or after `wgt setup` run on the server
itself (sync before the next client change there, since after `--name` a rotated
or removed config's old copy no longer matches). The server's copy is the live
one, so it wins:

| On your machine | What happens |
|---|---|
| no copy | added as `<server>.<config>.conf` |
| a copy with the same private key (a rename keeps keys), or the same `# wireguard-tools client: <config> on <server>` line (a rotate changes keys) | replaced if different, keeping its file name; the old text is kept as `backups/<file>.<time>.bak` |
| a file named `<server>.<config>.conf` (in any case: the Mac ignores it) that isn't a copy | left alone, with a warning |
| a copy of a config the server no longer has | moved to `backups/<file>.<time>.bak` |
| another file with the same private key (a copy you made, say in another device's folder) | left alone, with a warning; the copy named `<server>.<config>.conf` is the one kept up to date |
| a `warped.*` file (wireguard-tunnels' copy of a jump file (a carrier) it runs WARP inside; same key and header, its own text) | never touched: not matched, replaced or renamed |
| `warp.<device>.conf` (wireguard-tunnels' WARP-only tunnel) | never touched; a config that would get that name (a server called `warp`) isn't delivered, with a warning |

A copy found in another device's folder (after a device rename) is updated where
it is, with a note: the folder also holds wireguard-tunnels' files, so renaming
it is yours to do. A failed copy only warns; the command itself still counts as
done.

These copies hold each config's private key, and so do the `.bak` files (a
rotated config's old key included): delete `.bak` files you don't need.

### Adding jumps from your machine

Keep your jump files on your machine and let `wgt-ctl` put them on servers:
save one as `~/wg-tunnels/fleet/servers/<server>/carriers/<any name>.conf` (it stays
there after it's pushed; `jump-add`'s list shows which are on the server), then

```bash
wgt-ctl boba jump-add                  # pick it by number (or: all)
```

`jump-add` uploads the file and runs [`wgt jump add`](#jumps) there. The first
time it sees a file it asks where it leaves ("Paris, France"), and whose network it
is when the file doesn't say (Proton's and `nord.sh`'s do; Enter: none), and suggests
a code from the place and the file's country tag if it has one (Proton's `FR#252`
gives `par-fr`); the answers are written into the file as a `# jump: par-fr Proton
Paris, France` line: code, provider (`-`: none), place (edit it to rename the jump
before pushing). Pushing a file again updates its
jump. Pushing one whose code the server already has from another file (or from a
`wgt jump add` on the server) asks first, since that jump's clients move to the new
tunnel. `wgt-ctl boba client add` also offers to push staged jump files that
aren't on the server yet, so they show up in its exit menu.

### Moving or rebuilding a server

`move` rebuilds a server from its own backup, on a new machine, or on the same
one when you just want a fresh copy. Anything after `--` goes to setup.

**Use a [hostname as the endpoint](#changing-a-setting):** after a move you then only
point its DNS record at the new IP, and devices need nothing.

**A new machine** must be a fresh Debian or Ubuntu server you can SSH to as root,
with UDP 51820 (or your `--port`) open in the provider's firewall. `move`'s tests
only check outgoing traffic, so they won't catch a closed port: devices just fail
to connect.

```bash
wgt-ctl dengar move --to 203.0.113.50                              # to a new machine
wgt-ctl dengar move --to 203.0.113.50 -- --endpoint vpn.example.com
wgt-ctl dengar move                                                # a fresh copy, on the same machine
```

`move` asks you to type the server's name before step 1 unless `--yes`, though in
a terminal setup's `Continue?` still appears in step 4, with devices down. It needs
the checkout at `/opt/wireguard-tools`. `--user` sets the new machine's login, and
`--branch` the branch to clone, which is `main` unless you say otherwise, even if
the server was on another.

1. Back up the server and fetch the archive to `~/wg-tunnels/fleet/servers/<server>/backups/`.
2. Prepare the new machine: log in, install, clone; no setup yet.
3. Bring the old server down: `wgt rollback`, keys kept. Its devices are cut off
   from here until step 4 finishes; both can't run at once, as they'd share the
   WARP account and jump keys.
4. Restore the backup on the new machine (`wgt restore`), which runs setup with
   your flags: same keys, configs, jumps and WARP account.
5. Run `wgt test` and `wgt tunnel test`.
6. Point the server's `login` at the new machine. It then asks
   whether to tear wireguard-tools off the old machine, including its backup
   archives (asked at a terminal, `--yes` or not: only a person decides that).

Without `--to`, the same steps run on the same machine, except that step 3 also
deletes its keys and configs (`rollback --purge`) and re-clones the checkout, so
the archive is the only way back: fetched to your machine, and still in
`/var/backups/wireguard-tools/` there, since a purge keeps archives.

If the endpoint changed, every config was rewritten; `move`'s last step copies
them to `~/wg-tunnels` (`wgt-ctl <server> sync` if that was interrupted).

**After a move or rebuild, re-link its pucks.** If you use [tunnel-puck](appliances/tunnel-puck/README.md),
a puck that serves this server keeps its link (the WireGuard tunnel the puck dials out to
the server) pointed at the old machine, or at keys from before the restore. So its exits
stay down even though `move` passed. `move` names those pucks before step 1 (from
`~/wg-tunnels/fleet/appliances/*/puck/gateways/`) and ends with the command for each. The
checklist:

1. For each puck it names: `bin/tpk-ctl <puck>.<gateway> link`, then
   `bin/tpk-ctl <puck>.<gateway> test` (all PASS).
2. A device on a puck exit: its traffic leaves from the puck's network again
   (`curl https://ifconfig.me`).
3. Only then tear the old machine down, if `move` didn't already.

**If step 4 or 5 fails,** the list still points at the old machine, which is down
but intact, and `move` offers to bring it back (`wgt setup` there). The new machine
is left as it is: run `/opt/wireguard-tools/bin/wgt rollback --purge` on it before you
retry, and as soon as you can if you brought the old one back, since they share
accounts. Without `--to`, the archive is the way back. On the server, clone the tools
to `/opt/wireguard-tools` if they're gone, copy the archive there, run
`/opt/wireguard-tools/bin/wgt rollback --purge` if it got part-way, then
`/opt/wireguard-tools/bin/wgt restore` it. `move` checks the branch can be cloned
before it purges anything.

**If your own machine dies part-way,** nothing resumes the move, and the server's
`login` still names the old machine. Check the new one (`ssh root@<new>
/opt/wireguard-tools/bin/wgt summary`). If it isn't healthy, follow the step above. If
it is, point the server's `login` at it, delete the uploaded archive
from its `/root`, and run `wgt rollback --purge` on the old machine.

### Updating servers

Servers run their checkout directly (the watchdog timers too, every 10-30s), so new
code runs as soon as it's pulled; but files already generated don't change until
`wgt setup` runs.

With `wgt-ctl`:

1. Check which generated files would change on each server (read-only):
   `tools/render-diff.sh`. Pull your own clone first: it compares that with each
   server. It covers `wg0.conf`, the WARP and jump tunnels, the
   rules, the watchdog units, the drop-in, the sysctl file and the package list.
   "identical" everywhere means a pull is all it takes. It doesn't compare client
   configs: setup only updates their endpoint, address, DNS, MTU and allowed IPs, so
   a change to `client.conf.tmpl` reaches only configs added or rotated afterwards.
2. If you have a staging server, try it there first, with whatever testing the change
   was planned for (below).
3. **If step 1 showed no differences:** `wgt-ctl all pull`. That's all.
4. **If it showed differences, but not in `wg0.conf`:** `wgt-ctl all pull`, then
   `wgt-ctl all setup --yes`. Setup restarts `wg0` only if its settings changed, not
   for comment-only changes. In a terminal it still asks `Continue?` once per server.
5. **If `wg0.conf` is among them:** don't pull them all and set up later. Do one
   server at a time, staging first if you have one: `wgt-ctl <server> pull &&
   wgt-ctl <server> setup --yes && wgt-ctl <server> test`, then the next.

**Why one at a time when `wg0.conf` changed** (its hooks or rules, as when the hooks
gained `iptables -w` and the IPv6 INPUT rule for the WireGuard port): that server's
`setup` restarts `wg0`, so every client's tunnel drops for a few seconds and reconnects by
itself. And until that setup, the server runs the new code against its old files, so
`wgt test` or `status` can flag a rule the old hooks lack.

On a single server without `wgt-ctl`: first, from your own machine with its
clone pulled, `tools/render-diff.sh root@<server>` shows which generated files
would change (step 1 above). Then on the server: `git -C /opt/wireguard-tools pull
--ff-only && wgt test`, and `wgt setup --yes` if render-diff showed differences.

**A staging server, if you have one.** A server no one depends on lets a change be
tried before the live ones get it. Nothing requires one. How much to try there is
decided when the change is planned, by what it could break, and done before the live
servers pull:

- Nothing generated changes (`render-diff.sh` "identical" everywhere), or only
  `wgt-ctl`'s side: a pull and `test` on staging, or nothing.
- `wg0.conf`, hooks, rules or watchdogs: back it up, pull and set up, then the full
  trial, `tools/trial.sh --staging <name> <jump.conf>`, and the watchdogs under real
  timing, `tools/canary-timing.sh --staging <name>` (about 12 minutes). Both are
  destructive and run on the server as root. Each confirms twice: `<name>` must be
  the server's own name, and it's asked for again before anything changes (`--yes`
  instead, where there's no terminal).
- Puck or router scripts: as well as the server, a puck linked to it
  (`tpk-ctl <puck>.<gateway> test`, all PASS) or the router (`wrt-ctl <router>
  check`).

Without one, the first live server you update is the test: pick the one that
fewest people use, and finish it before you start the next.

A new `wgt` command or flag works on a server only once that server has
pulled.

## Pucks and OpenWrt routers

Two companions, each with its own README, use the same servers and the same
`~/wg-tunnels`:

- **[Tunnel Puck](appliances/tunnel-puck/README.md)** (`bin/tpk-ctl`): a small computer or an
  OpenWrt router left on a friend's home network, so your clients can exit from that
  home. tunnel-puck calls the server it serves a **gateway**. To that server, the puck
  is a wgt **jump** (or, with tunnel-puck's own routing, a set of rules). Its settings
  are in `fleet/appliances/<puck>/puck/`. Its interfaces are named `wgpk_` plus the other
  end's name: `wgpk_<gateway>` on the puck, `wgpk_<puck>` on the gateway.
- **[OpenWrt](appliances/routers/openwrt/README.md)** (`bin/wrt-ctl`): an OpenWrt router as a WireGuard client router,
  its LAN through one of its configs at a time, with a kill switch and a LuCI page.
  The router is a device here: its tunnels are `devices/<device>/config/`, which
  `wrt-ctl <router> add <server>` fills through `wgt-ctl client add`. Its settings are
  `fleet/appliances/<device>/router/`.

Both are **appliances**, hardware you own and place: each box has one folder,
`fleet/appliances/<name>/`, with a folder per role (`puck/`, `router/`; a box can be
both), its one Wi-Fi list `wifi.conf` (what it joins), on OpenWrt an `ap.conf` (the Wi-Fi it
broadcasts: either tool's `ap sync` makes its access points), and a `README.md` for your notes.
See [appliances/README.md](appliances/README.md) ([In the Store](appliances/README.md#in-the-store)
has both lists).

Every box also gets **[pucknet](appliances/pucknet/README.md)**: cable one box's WAN into
another's LAN, and each reaches the other at `10.102.0.<slot>` (its LuCI, SSH) and the devices
on its LAN at `10.102.<slot>.x`, with no setup once each box has had its `sync` (a router)
or `init` (a puck); on any other uplink it stays all but silent. Its keys
come from one secret in `fleet/pucknet.json`, which never leaves this machine: back it up.
`bin/pucknet` gives this computer its route there when its internet comes from
another network ([Reaching the Boxes](appliances/pucknet/README.md#reaching-the-boxes-from-this-computer)).

Both stream their scripts to the router or puck over ssh, as `wgt-ctl` does; on
OpenWrt they share `appliances/routers/openwrt/scripts/openwrt-lib.sh` (packages, netifd, Travelmate's
Wi-Fi).

## Troubleshooting

In [TROUBLESHOOTING.md](TROUBLESHOOTING.md): common problems, and registering WARP on another machine.

## How it works

What setup builds on the server (interfaces, routing, the files it keeps) is in the
[reference](docs/reference.md#how-it-works); every address range the tools use is in
[NETWORKS.md](NETWORKS.md). You don't need either to use the tools.

## Development

[DEVELOPING.md](DEVELOPING.md) has the module map, the conventions, how to run the
tests and how to edit the templates.

**Contributing:** issues and pull requests are welcome; follow DEVELOPING.md's conventions,
and run `./test.sh all` before you send a change.

## License

[MIT](LICENSE).
