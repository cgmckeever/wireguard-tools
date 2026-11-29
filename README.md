# wireguard-tools

*WireGuard fleet management, with secondary exits through jump servers and Cloudflare WARP*

## Contents

- [Overview](#overview): [terms](#terms)
- [Quick start](#quick-start): a single server, or [from your own machine](#or-from-your-own-machine); [conventions](#conventions)
- [Server management](#server-management): setup and its settings, [devices and configs](#devices-and-configs), [static addresses](#static-device-addresses), [groups](#groups-who-can-reach-what), [why route through Cloudflare?](#why-route-through-cloudflare), [jumps](#jumps), [backups and restore](#check-back-up-restore-clean-up), [history](#history-what-changed-when-and-who-did-it), [rotating WARP accounts](#rotate-warp-accounts)
- [Fleet management](#fleet-management): `wgt-ctl`, your servers from your own machine, [moving or rebuilding one](#moving-or-rebuilding-a-server)
- [Pucks and OpenWrt routers](#pucks-and-openwrt-routers): Tunnel Puck and OpenWrt, their own READMEs
- [Updating servers](#updating-servers)
- [Troubleshooting](TROUBLESHOOTING.md) (its own file)
- [How it works](#how-it-works): interfaces, routing, [files](#files); every address range in [NETWORKS.md](NETWORKS.md)
- [Development](#development)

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

| Term | Means |
|---|---|
| **WireGuard Server** (*the server* below) | the machine you ran `wgt setup` on. `host` is its name as an exit |
| **device** | a phone, laptop or router that connects to a WireGuard Server. The `wgt client` commands manage its configs |
| **config** | one WireGuard tunnel for a device, with its own key and address. A device can have several; it picks its way out by turning on one of them in its WireGuard app. Configs belong to one WireGuard Server: a device using two servers has configs on each. The commands and tables say *client* for a config |
| **exit** | where a config's traffic leaves: **`host`** (the WireGuard Server) or a **jump**. |
| **WARP / plain** | a `warp.` config's traffic also goes through Cloudflare WARP; a plain config's doesn't |
| **jump file** | the WireGuard file that connects the WireGuard Server to a jump, from a VPN provider or your own server. It isn't a device config |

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

## Quick start

Two ways in. The steps below set up **a single server**, working on it directly.
For **one server or more, managed from one place**, the better way is
[`wgt-ctl` from your own machine](#or-from-your-own-machine): the same setup over
SSH, then every server driven from there ([Fleet management](#fleet-management)).

On a fresh server, as root (`sudo -i`):

```bash
apt-get update && apt-get install -y git python3
git clone https://github.com/cgmckeever/wireguard-tools.git /opt/wireguard-tools
/opt/wireguard-tools/bin/wgt setup --name myvpn     # from then on, just: wgt ...
```

Setup installs everything else it needs (WireGuard, iptables, curl, qrencode,
magic-wormhole, the WARP client) and links `/usr/local/sbin/wgt`. It asks a few
questions; Enter takes the default. The tools themselves need Python 3.8+.

1. **Open UDP 51820** (or your `--port`) in your VPS provider's firewall or
   security group. Setup opens it on the server itself (ufw or iptables) but
   can't reach the provider's firewall; this is the usual reason devices can't
   connect.
2. **Add a device:** `wgt client add phone` makes two configs, `phone` (out
   of the WireGuard Server) and `warp.phone` (out through WARP), and prints a QR code
   for each. Scan one or both in the WireGuard app; with both, you switch
   between them there.
3. **Check it:** `wgt summary` (or `wgt test`).

### Or from your own machine

For one server or a fleet: clone this repository on your own machine and put
its `bin/` on your PATH ([Your servers](#your-servers)); you need SSH as root
to the server. Then:

```bash
wgt-ctl init --address 203.0.113.10 --name dengar   # installs and runs setup over SSH
wgt-ctl dengar client add phone                     # any wgt command, on that server
```

`init` asks for anything you leave out and adds the server to your list
([Adding a server](#adding-a-server)); step 1, the provider's firewall, still applies.

### Conventions

- **`wgt`** runs as root on the server (`wgt help` lists everything).
  **`wgt-ctl`** runs on your own machine and drives your servers over SSH:
  `wgt-ctl <server> <any wgt command>`, plus setting up new servers, updates
  and backups. See [Fleet management](#fleet-management).
- Setup is safe to re-run, and files are backed up before they change (not
  `wg-tools.state`). `wgt` commands that change a server take **`--dry-run`**
  (show what would change, change nothing) and **`--yes`** (`-y`, skip the step-by-step prompts).
  `wgt-ctl`'s own commands, such as `move` and `remove`, have no dry run.
- **Scripts and AI agents (no terminal):** nothing waits on a prompt. With no
  terminal, `wgt setup` needs `--yes` and doesn't ask; run it with `--dry-run`
  first to see what it would change. From `wgt-ctl`, always name the server;
  `move`, `remove` and `forget` also need `--yes`, and `init` needs `--address`
  and `--name`.
- Private keys are never printed except inside a config's QR code.
- In this README, `dengar` and `boba` are example server names, and `<server>`
  stands for yours.

## Server management

Everything in this part runs on one server, logged in as root: `wgt …`.
[Fleet management](#fleet-management) then runs these same commands on all
your servers from your own machine.

### Set up a server

[Quick start](#quick-start)'s last line is this command. Re-run it any time to
change settings; `wgt setup --name dengar --dry-run` first shows exactly what it
would change.

#### Settings

All optional. They're saved in `/etc/wireguard/wg-tools.state`, so re-runs and
`wgt client` commands reuse them. Each can also be set as an environment variable
(flag > env > saved > default). Only `wgt setup` and `wgt restore` take them
(and `wgt client` takes `--allowed-ips`); other commands refuse them.

| Flag | Env | Default | What it sets |
|------|-----|---------|--------------|
| `--name <name>` | `SERVER_NAME` | short hostname | server name; config files are `<name>.<config>.conf` |
| `--port <port>` | `WG_PORT` | `51820` | UDP port devices connect to |
| `--endpoint <host-or-ip>` | `ENDPOINT` | detected public IPv4 | address written into configs (a hostname lets you move servers without re-sending configs) |
| `--location "<place>"` | | its city, looked up once (ipinfo.io) | where the WireGuard Server is, shown as `host:<place>` in client lists |
| `--dns <ip>` | `WG_DNS` | `1.1.1.1` | DNS server given to devices |
| `--allowed-ips <cidrs>` | `CLIENT_ALLOWED_IPS` | `0.0.0.0/0, ::/0` (all traffic) | which traffic a device sends through the tunnel, for new configs (or per config with `add`/`rotate`). Use your subnets (`"10.4.5.0/24, fd…::/64"`) to send only VPN traffic |
| `--subnet <cidr>` | `WG_SUBNET` | random `10.<200-255>.<200-255>.0/24` | devices' IPv4 network, /16 to /30 (server is `.1`) |
| `--subnet6 <cidr>` | `WG_SUBNET6` | random `fd…::/64` | devices' IPv6 network; `off` disables IPv6 for devices |
| `--mtu <bytes>` | `WG_MTU` | `1280` | tunnel MTU for server and devices (1280 minimum, at most `--warp-mtu`) |
| `--history-months <n>` | `HISTORY_MONTHS` | `12` | how many months of [history](#history-what-changed-when-and-who-did-it) to keep, 1 to 120 |
| *Rarely needed:* | | | |
| `--warp-mtu <bytes>` | `WARP_MTU` | `1280` | MTU of the WARP tunnel |
| `--wg-if` / `--warp-if` | `WG_IF` / `WARP_IF` | `wg0` / `warp` | interface names |
| `--table <n>` | `RT_TABLE` | `100` | routing table used for WARP |
| *(env only)* | `WGCF_VERSION` | `latest` | wgcf release to install, e.g. `v2.2.22` |
| *(env only)* | `WGCF_SHA256` | | pin the wgcf binary's checksum |

A subnet this host already routes is refused, since it could cut off the way to
the host, and `--wg-if` or `--warp-if` can't rename a running interface (`wgt
rollback` first). Setup also takes, for one run (not saved): `--force` (reinstall wgcf,
regenerate the WARP profile, take over configs these tools didn't create) and
`--new-server-keys` (a new server keypair: every config stops working until
rotated with `wgt client rotate`).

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

#### Prompts

The first setup asks for the client subnet, offering a random
`10.<200-255>.<200-255>.0/24` that doesn't overlap a route the server already has
(`Client subnet [10.214.237.0/24]:`; Enter takes it). `--subnet` sets your own
instead; `--yes` or `--dry-run` skip the question and take the offer.

Each run lists the settings and where each came from (flag, env, entered,
saved, default, detected, random), shows what changed since the last setup,
and asks `Continue? [Y/n]` before changing anything. `--yes` skips the
step-by-step prompts but not this final question in a terminal. With no terminal
(a script), setup needs `--yes` and doesn't ask; `--dry-run` shows the settings
without asking, then each change it would make.

If the server name (`--name`) differs from the machine's hostname, setup then
asks `Update hostname <current> to <name>? [Y/n]`. Yes sets it with
`hostnamectl` (keeping any domain part), updates `/etc/hosts`, and stops
cloud-init from restoring the old name at boot; `wgt rollback` puts all three
back (the name only if nobody renamed the host since). It only asks in a terminal
without `--yes`; names with `_` aren't valid hostnames and are skipped.

**If the terminal goes away.** Once you've answered `Continue?`, losing the terminal
doesn't stop setup, so it's safe to run over an SSH session that itself goes through this VPN. It
ignores hangups, and between stopping `wg0` and starting it again it also ignores
Ctrl-C and SIGTERM, since stopping there would leave `wg0` down. A question that
finds the terminal gone counts as no: without `--yes`, setup stops at the next
confirmation, and a re-run finishes the job. `wgt log` shows how far it got. If
`wg0` won't start again, setup removes the rules that start left and exits with an
error, and devices stay off: reach the server over its public IP, fix the cause and
re-run `wgt setup`.

#### What setup does

Setup runs in two stages:

1. **WARP tunnel:** installs `wgcf` (an unofficial command-line client for
   WARP), registers a free WARP account, brings up the `warp` interface and
   tests it. (Registration refused? See
   [Register WARP on another machine](TROUBLESHOOTING.md#register-warp-on-another-machine).)
2. **WireGuard server:** creates `wg0` with server keys, NAT for both ways out
   (WARP and the public interface), forwarding and systemd units, plus the
   [watchdogs](#how-it-works). Jumps, if any, get their tunnel files refreshed.
   Static addresses and groups are applied last, because restarting `wg0` empties
   their chains.

If WARP can't be set up (wgcf can't be fetched, registration is refused, its unit
won't start, its tests fail), setup warns and still finishes: plain configs work,
`warp.` ones are blocked until it does; fix it and re-run setup. A wgcf checksum
mismatch (or published checksums that don't list the binary: pin one with
`WGCF_SHA256`) or a changed default route (`default route changed` in [Troubleshooting](TROUBLESHOOTING.md)) does stop setup.

### Devices and configs

#### Adding a device

`wgt client add <device>` makes the device's configs (see [Terms](#terms) for
the names). By default it makes the plain and the `warp.` config for each exit
you pick; when the server has jumps, it asks which exit(s), or take them with
`--exit`:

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
| `--allowed-ips "<cidrs>"` | this config's allowed IPs instead of the default (e.g. your subnets only, for a split tunnel) |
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

These commands act on one config, not the whole device: `wgt client disable
phone` leaves `warp.phone` working. To cut off or remove a device, run the
command for each of its configs. To rename a device, use `wgt device rename`;
`wgt client rename laptop x` moves only that config, to a new device called `x`.

`list` shows each config's EXIT (`host:Atlanta`, the server's
[location](#settings), or `jump:Paris, France`) and WARP (on/off). In a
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
it switches configs. A **static address** doesn't: each device has a number, and
`10.9.8.<number>` reaches it from the WireGuard Server it's connected to, and
from other devices on that server in the same [group](#groups-who-can-reach-what),
whichever of its configs is on. The server you're connected to is always
`10.9.8.1`.

These addresses work within one WireGuard Server: a device connected to dengar
can't reach one connected to boba. Keeping a device's number the same on every
server just means there's only one to remember.

```bash
ssh 10.9.8.1                           # from a device in the server group: the server it's connected to
ssh 10.9.8.4                           # from the server or a device sharing a group: the device numbered 4 (it must be running sshd)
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
  `10.9.8.1` if the server made it, so firewall rules on a device can rely on it.
- **IPv4 only.**
- **Split tunnels:** a config with a narrower `--allowed-ips` must also allow
  `10.9.8.0/24`: edit the tunnel on the device, or run `wgt client rotate
  <config> --allowed-ips "…, 10.9.8.0/24"` (new keys, so re-send it).
- **The network is fixed.** A server's subnet can't overlap `10.9.8.0/24` (setup
  refuses one that does), and a device on a LAN using that range will clash.
- **SSH host keys:** every server answers at `10.9.8.1`, so `ssh 10.9.8.1` warns
  that the host key changed when a device switches servers.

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
- **`server` covers the server's tunnel addresses** (`10.9.8.1`, and the first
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

### Jumps

A jump is another server that configs can leave through instead of
the WireGuard Server: a VPN provider's server in a city you pick, or a server of your own.
Each jump has a short code such as `par-fr`. Through `warp.par-fr.<device>`,
the traffic goes into a WARP tunnel that itself runs inside the jump tunnel, so
Cloudflare places it near the jump: sites see a Cloudflare IP there (fewer
CAPTCHAs and blocks than a VPN's own IPs), and the jump sees only encrypted
WARP traffic. Through `par-fr.<device>`, sites see the jump's IP.

```
warp.par-fr.phone: phone -> wg0 (the WireGuard Server) -> wx-par-fr (WARP) -> inside px-par-fr (jump, Paris) -> Cloudflare, Paris
par-fr.phone:      phone -> wg0 (the WireGuard Server) -> px-par-fr (jump, Paris) -> sites
```

(`px-`/`wx-<code>` are the server's interfaces for the jump and its WARP; see
[How it works](#how-it-works).)

**The jump file.** Any WireGuard file with one peer and an IPv4 address works:
it's the client side of the jump, since the WireGuard Server connects to the jump as a
client. A jump file holds one WireGuard key, and a key can only be connected from
one place, so use each file on only one of your servers.

**Proton VPN** is a good source of jumps in many cities. At
account.protonvpn.com: Downloads -> WireGuard configuration; platform Linux;
NetShield off; Moderate NAT, NAT-PMP and VPN Accelerator off; pick a server in
the city; Create; download (one per server per city).

**Add the jump** on the server, giving it a code (2-6 of a-z, 0-9 and `-`,
starting with a letter, not ending in `-`, and not `host`, `warp` or `all`) and a
`--label`, its full name (a server can have up to 20 jumps):

```bash
scp paris.conf root@<server>:                     # from your machine, first
wgt jump add par-fr paris.conf --label "Proton Paris, France"
wgt jump add par-fr - --label "Proton Paris, France" < paris.conf    # or read it from stdin
rm paris.conf                                     # it holds the jump's key
```

**The label: the provider, then the place** (`Proton Paris, France`, `Nord
Anchorage, AK`; a tunnel-puck jump is named for its puck). It's what people see of
the jump: client lists and the exit menu, `wgt jump list`, each config's `# exit:`
line (`# exit: par-fr = Proton Paris, France (jump -> Cloudflare WARP)`), and an
OpenWrt router's path for that tunnel (`LAN → boba → Proton Paris, France (par-fr) →
WARP`, in `wrt-ctl status` and LuCI's WireGuard Routing page). Naming the provider
there says at a glance whose network the traffic leaves from.

**To change a label** later, add the jump again from its stored copy with the new
one: the same keys and WARP account, no restart (the tunnel's settings don't
change), and its configs' `# exit:` lines are rewritten. Then `wgt-ctl <server>
sync` brings those configs to your machine, and `wrt-ctl <router> sync` to a router:

```bash
wgt jump add par-fr /etc/wireguard/exits/par-fr.proton.conf --label "Proton Paris, France"
```

`jump add` registers a separate WARP account for the jump, wires its routing
into `wg0` live (devices stay connected), and checks the result:
`jump 'par-fr' works: ip=104.28.x.x colo=CDG loc=FR warp=on` (`colo` is
Cloudflare's data centre: CDG is Paris). Adding the same code again replaces
its jump file, and a new `--label` goes into its configs' `# exit:` line too.
`jump add` makes no device configs: add those with
`wgt client add <device> --exit par-fr`.

```bash
wgt jump list              # jumps: state (up; up, no WARP; partly up; idle), configs, endpoint
wgt jump test              # bring each one up and check it (up to 25s each for its WARP)
wgt jump test par-fr       # that one alone
wgt jump remove par-fr     # refused while configs use it (no code: pick from a list)
```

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
`0.0.0.0/0`, and clear of the server's subnet and `10.9.8.0/24`. Its WARP is never
started, and `jump test` checks the jump's handshake without tracing the internet
through it. `jump list` shows them after its name: `Pat's house (routes 10.20.30.0/24)`.

**On demand.** A jump is only up while one of its configs is connected, so an
idle jump holds no connection. A device switching to an idle jump's config waits
for it to come up the first time: the watchdog checks every 10 seconds, and a
`warp.` config then waits a few seconds more for the jump's WARP. While a jump
is down, or broken, its configs are blocked, never sent out another way.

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

### Restoring from a backup by hand

With `wgt-ctl`, [`move`](#moving-or-rebuilding-a-server) does all of this. By
hand:

```bash
# old server
wgt backup
wgt rollback   # keys kept; devices are down from here (both can't run at once: shared WARP accounts, jump keys)

# your machine: fetch it, then put it on the new server (or use wormhole send/receive)
scp 'root@<old>:/var/backups/wireguard-tools/wireguard-tools.*.tar.gz' .
scp wireguard-tools.<host>.<date>.tar.gz root@<new>:

# new server: install and clone only (the first two lines of Quick start), do NOT run setup
/opt/wireguard-tools/bin/wgt restore wireguard-tools.<host>.<date>.tar.gz
rm wireguard-tools.<host>.<date>.tar.gz   # it holds private keys
```

`restore` needs a clean server: a new one, or one after `wgt rollback --purge`. It
refuses a server that's set up, and one after a plain rollback, whose kept configs
would mix with the archive's. An archive from before config names said WARP (before
about 2026-11-06) is refused too, because a config named plainly used WARP then and
would leave straight out now: run `restore --old-names`, then give those configs
their `warp.` names (`wgt client rename phone warp.phone`).

`restore` brings over the server keys, every config (same keys, addresses and
allowed IPs), the settings, the static numbers, the WARP account (so it doesn't
need to register again) and the jumps, then runs setup.

The new server records its own default route and public interface, and an IP
endpoint is re-detected: if the address changed, configs are rewritten and
listed for re-sending, as for any [endpoint change](#changing-a-setting). With a
[hostname endpoint](#changing-a-setting), devices need nothing.

Setup checks the restored subnet against this host's routes. If it overlaps one,
setup stops with the files restored: run `/opt/wireguard-tools/bin/wgt setup --subnet
<free subnet>` (configs move; re-send them), or pass `--subnet` to `restore` up
front. The location is looked up again for the new machine (or pass `--location`).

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
restore the backed-up wgcf files ([Files](#files)), then run `wgt setup`. A server
that needed [Register WARP on another machine](TROUBLESHOOTING.md#register-warp-on-another-machine)
will probably be refused here too.

## Fleet management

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
      carriers/    jump files waiting to be pushed
    appliances/glmini1/     one box you own and place
      README.md    your notes, and what the tools found (model, OS, ports, roles)
      wifi.conf    its Wi-Fi, whatever its roles
      ap.conf      OpenWrt: the Wi-Fi it broadcasts (its access points)
      puck/        tunnel-puck's settings: it's a puck (puck.conf, gateways/)
      router/      wrt-ctl's settings: it routes its LAN through WireGuard (router.conf, backups/)
    device-list.json each device's static number, across servers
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

Its subnet question offers the next free subnet in order (`10.200.200.0/24`,
`10.200.201.0/24`, ...) that none of your other servers uses, instead of a random
one, so your servers' subnets don't overlap as long as all of them are reachable.

### Commands

Most commands have the shape **`wgt-ctl SERVER COMMAND [arguments]`**.
`SERVER` is a server's name, its number in the list, or `all`.
A few commands aren't about one server and take no `SERVER` (last group below).

**One server: `wgt-ctl SERVER COMMAND`.** Any `wgt` command runs on that server,
exactly as if you'd typed it there (flags too: `wgt-ctl boba setup --dry-run`):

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
```

**Every server: `wgt-ctl all COMMAND`.** Runs on each server in turn; one
failing doesn't stop the rest. Takes any `wgt` command, plus `pull`, `backup`,
`branch` and `sync`:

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
wgt-ctl [list]                         # the servers: branch@commit (or unreachable), jump files in carriers/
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
`summary`, `all`, `help`, `list` or any command's name; a name is up to 32 of `A-Za-z0-9_-`, starting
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
menu; `device rename` (on one server or `all`); `jump add` and `jump-add` (a
jump's label is in its configs); and `setup`, `restore`, `init` and `move`, which
rewrite every config. `wgt-ctl <server> sync` (or `all sync`) does it on demand:
after a copy that failed or was interrupted, or after `wgt setup` run on the server
itself (sync before the next client change there, since after `--name` a rotated
or removed config's old copy no longer matches). The server's copy is the live
one, so it wins:

| On your machine | What happens |
|---|---|
| no copy | added as `<server>.<config>.conf` |
| a copy with the same private key (a rename keeps keys), or the same `# wireguard-tools client: <config> on <server>` line (a rotate changes keys) | replaced if different, keeping its file name; the old text is kept as `<file>.<time>.bak` |
| a file named `<server>.<config>.conf` (in any case: the Mac ignores it) that isn't a copy | left alone, with a warning |
| a copy of a config the server no longer has | renamed to `<file>.<time>.bak` |
| another file with the same private key (a copy you made, say in another device's folder) | left alone, with a warning; the copy named `<server>.<config>.conf` is the one kept up to date |
| a `warped.*` file (a carrier wireguard-tunnels swept; same key and header, its own text) | never touched: not matched, replaced or renamed |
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
time it sees a file it asks what it is ("Paris, France") and suggests a code
from that name and the file's country tag if it has one (Proton's `FR#252` gives
`par-fr`); the answer is written into the file as a `# jump: par-fr Paris, France`
line (edit it to rename the jump before pushing). Pushing a file again updates its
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

If the endpoint changed, every config was rewritten; `move`'s last step copies
them to `~/wg-tunnels` (`wgt-ctl <server> sync` if that was interrupted).

**After a move or rebuild, re-link its pucks.** A [tunnel-puck](appliances/tunnel-puck/README.md)
whose gateway this server is keeps its link pointed at the old machine (or at keys from
before the restore), so its exits stay dark even though `move` passed. `move` names
those pucks before step 1, from `~/wg-tunnels/fleet/appliances/*/puck/gateways/`, and
ends with the line for each. The checklist:

1. For each puck it names: `bin/tpk-ctl <puck>.<gateway> link`, then
   `bin/tpk-ctl <puck>.<gateway> test` (all PASS).
2. A device on a puck exit: its traffic leaves from the puck's network again
   (`curl https://ifconfig.me`).
3. Only then tear the old machine down, if `move` didn't already.

Without `--to`, the same steps run on the same machine, except that step 3 also
deletes its keys and configs (`rollback --purge`) and re-clones the checkout, so
the archive is the only way back: fetched to your machine, and still in
`/var/backups/wireguard-tools/` there, since a purge keeps archives.

`move` asks you to type the server's name before step 1 unless `--yes`, though in
a terminal setup's `Continue?` still appears in step 4, with devices down. It needs
the checkout at `/opt/wireguard-tools`. `--user` sets the new machine's login, and
`--branch` the branch to clone, which is `main` unless you say otherwise, even if
the server was on another.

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

## Pucks and OpenWrt routers

Two companions, each with its own README, use the same servers and the same
`~/wg-tunnels`:

- **[Tunnel Puck](appliances/tunnel-puck/README.md)** (`bin/tpk-ctl`): a small computer or an
  OpenWrt router left on a friend's home network, so your clients can exit from
  that home (a wgt **jump**, or tunnel-puck's own routing). Its settings are
  `fleet/appliances/<puck>/puck/`; on each end its interfaces are `wgpk` and the other end's
  name (`wgpk_<gateway>` on the puck, `wgpk_<puck>` on the gateway).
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

Both stream their scripts to the router or puck over ssh, as `wgt-ctl` does; on
OpenWrt they share `appliances/routers/openwrt/scripts/openwrt-lib.sh` (packages, netifd, Travelmate's
Wi-Fi).

## Updating servers

Servers run their checkout directly (the watchdog timers too, every 10-30s), so new
code runs as soon as it's pulled; but files already generated don't change until
`wgt setup` runs.

On a single server without `wgt-ctl`: first, from your own machine with its
clone pulled, `tools/render-diff.sh root@<server>` shows which generated files
would change (step 1 below). Then on the server: `git -C /opt/wireguard-tools pull
--ff-only && wgt test`, and `wgt setup --yes` if render-diff showed differences.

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
3. Then the rest: `wgt-ctl all pull`.
4. If step 1 showed differences, apply them with `wgt-ctl all setup --yes`.
   Setup restarts `wg0` only if its settings changed, not for comment-only
   changes. In a terminal it still asks `Continue?` once per server.

**When step 1 shows `wg0.conf` changed** (its hooks or rules, as when the hooks gained
`iptables -w` and the IPv6 INPUT rule for the WireGuard port), the first `setup` restarts
`wg0`: every client's tunnel drops for a few seconds and reconnects by itself. Until that
setup, the server runs the new code against the old files, so `wgt test` or `status` can
flag the rule the old hooks lack. So pull and set up each server together, one at a time,
staging first if you have one: `wgt-ctl <server> pull && wgt-ctl <server> setup --yes &&
wgt-ctl <server> test`, then the next. Don't pull them all and set up later.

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

## Troubleshooting

In [TROUBLESHOOTING.md](TROUBLESHOOTING.md): common problems, and registering WARP on another machine.

## How it works

Reference: what setup builds on the server. You don't need this to use the
tools. Every address range the tools use (the server's subnets, the devices'
`10.9.8.0/24`, tunnel-puck's links and LAN maps) is in [NETWORKS.md](NETWORKS.md).

The server has two WireGuard interfaces: `wg0`, which devices connect to,
and `warp`, its own tunnel to Cloudflare.

**WARP.** `wgcf` registers a free WARP account and produces a WireGuard
profile, written as `/etc/wireguard/warp.conf` with `Table = off`, so the
server's own routing is never touched and SSH stays reachable. Routing table
100 (`--table`) holds a default route through `warp` plus a blackhole fallback.
`warp.conf` re-adds the route through `warp` whenever it comes up, so
restarting WARP on its own doesn't cut devices off. `wg-quick@wg0` starts after
`wg-quick@warp` (and wants it, without requiring it).

**Routing by config.** Each config has its own address, and policy rules pick
its way out by that address:

| | `warp.` | plain |
|---|---|---|
| **host** | table 100 (the subnet's WARP rule) | `main`, then blackhole |
| **jump** `<code>` | table `200+n` (`wx-<code>`) | table `230+n` (`px-<code>`) |
| **routes-only jump** | (none) | its subnets: table `230+n`; the rest: `main`, then blackhole |

The WARP rule is one per address family for the whole subnet
(`from <VPN subnet> lookup 100`, priority 10000); every other config has its
own rule ahead of it (priority 9500). A plain host config's blackhole rule
right behind it (9501) stops traffic the server has no route for (IPv6 on an
IPv4-only server) instead of letting it fall through to WARP.

NAT and forwarding rules exist for every way out; each only matches its own
outgoing interface.

**Jumps.** Each jump `<code>` (e.g. `par-fr`) has two tunnels: `px-<code>`,
to the jump itself, and `wx-<code>`, its own WARP tunnel running
inside it. Each jump has an index *n* (in `exits.db`). Its WARP table
`200+n` holds a default route through `wx-<code>` and a blackhole fallback;
one rule per `warp.` config address (`from 10.4.5.7 lookup 201`, priority 9500)
sends that config's traffic there. The jump's WARP tunnel marks its own packets
(fwmark `0x5700+n`), and a rule sends marked packets to table `230+n`: a
default route through the jump tunnel `px-<code>`, again with a blackhole
fallback, so the jump's WARP can never connect from the server's own IP. A
plain jump config's rule points at table `230+n` directly (NATed out
`px-<code>`; IPv4 only, its IPv6 is blackholed). A routes-only jump's config instead
gets a plain host config's two rules, with one per subnet ahead of them
(`from 10.4.5.8 to 10.20.30.0/24 lookup 231`, priority 9450). The tunnels use `Table = off`
and aren't enabled at boot; the jump watchdog (`wg-tools-exit-watchdog.timer`,
every 10s) brings a jump up when one of its configs handshakes and down after
5 minutes with none, and starts the jump's WARP only when a `warp.` config
needs it (and stops it again once none active does). A jump tunnel that stops handshaking is restarted; a WARP inside it
that does gets a new source port, then a restart of the WARP alone. The tables, rules and blackholes live in
`wg0.conf` like everything else, so they're there even while a jump is down.

**WARP watchdog.** Cloudflare occasionally stops answering the WARP tunnel's
handshakes (seen after some reboots: packets go out, nothing comes back, and
`warp.` configs are blocked). A new source port fixes it within seconds.
`wg-tools-warp-watchdog.timer` checks every 30s; if `warp` has had no
handshake for 180s on two checks in a row, it moves `warp` to a new source
port (`wg set warp listen-port 0`, no restart) and logs it (`wgt log`).
`status` shows the last time it acted. `wgt setup` also restarts `wg0` if its
live rules have drifted from `wg0.conf`.

**Static addresses.** A config's own address stays what routing goes by, so a
[static address](#static-device-addresses) is only a forward. `wg0` also holds
`10.9.8.1/24`. Two NAT chains do the rest: `WGT-DEVICES` sends each static
address to the config in use, and `WGT-DEVICE-SRC` shows a sender as its own
static address. `wg0`'s `PostUp` creates them and what leads to them; the rules
inside them belong to `wgt watchdog devices`. A rule at priority 9300 makes a static address with no config in
use unreachable, so its packets never leave through a way out. Each client config
has a `# device-network:` line naming this network, for tools that read configs:
wireguard-tunnels adds it to the tunnels it narrows for WARP.

**Groups.** Everything from `wg0` to `wg0` goes through `WGT-PEERS`, and everything
from `wg0` to the server's tunnel addresses through `WGT-SERVER`. Both end in a
rejection, and `wgt watchdog devices` inserts what the groups allow above it, so an
empty chain refuses. `WGT-PEERS` only allows static-address traffic (ctstate DNAT),
in both directions, between devices sharing a group. IPv6 between devices is
always rejected.

**Rules in one place.** All routing/NAT/firewall rules live in `wg0.conf`'s
`PostUp`/`PostDown`, generated from one list so `PostDown` and `rollback` undo
exactly what `PostUp` did. Forward rules are inserted at the top so ufw/Docker
can't block them, and TCP MSS is clamped to avoid MTU stalls.

**IPv6.** Each config also gets an IPv6 address in a private `fd…::/64`
(picked at random once at setup and saved; `--subnet6` sets your own), with the
same host number as its IPv4 address (`10.4.5.5` → `fd…::5`). Its IPv6 is
NATed out the same way as IPv4: through WARP via WARP's own IPv6, which works
even on an IPv4-only server, with the same table 100 route and blackhole
fallback; plain host configs out the public interface, if the server has IPv6
(otherwise devices get IPv4 only). `wgt status` shows which. Configs'
`AllowedIPs` include `::/0` either way, so their IPv6 can't bypass the tunnel.
Turning IPv6 on for an existing server (`wgt setup --subnet6 <cidr>`, or a
plain re-run if it was off only because the kernel had IPv6 disabled) adds the
address to every config; re-send them. `--subnet6 off` disables it.

### Files

| Path | What |
|------|------|
| `/etc/wireguard/wg0.conf` | server interface + rules; `[Peer]`s rebuilt from `clients.db` |
| `/etc/wireguard/warp.conf` | WARP tunnel |
| `/etc/wireguard/wgcf/` | WARP account and profile |
| `/etc/wireguard/server.key`, `server.pub` | server keypair |
| `/etc/wireguard/clients.db` | one line per config: `name address public-key allowed-ips`, no private keys |
| `/etc/wireguard/clients.disabled` | names of disabled configs |
| `/etc/wireguard/clients.disabled-all` | the configs `client disable --all` turned off, for `enable --all` (gone once they're back) |
| `/etc/wireguard/clients.handshakes` | each config's newest handshake (public key, time), kept by the device watchdog for `client list` |
| `/etc/wireguard/devices.db` | each device's static number and groups: `device number [group,group]` |
| `/etc/wireguard/psk/<name>.psk` | per-config preshared keys |
| `/etc/wireguard/clients/<server>.<name>.conf` | config files (each one's private key is kept only here, in change copies and in backup archives, and with `wgt-ctl` in `~/wg-tunnels`) |
| `/etc/wireguard/wg-tools.state` | saved settings (including the location), recorded default route |
| `/etc/wireguard/wg-tools.backups` | each changed file's original, for `rollback` |
| `/usr/local/bin/wgcf` | the WARP client |
| `/etc/systemd/networkd.conf.d/99-wg-tools.conf` | keeps systemd-networkd from removing wg0's routing rules and routes when it restarts (an upgrade can restart it; without them `warp.*` and jump configs would leave straight out) |
| `/etc/sysctl.d/99-wg.conf` | `net.ipv4.ip_forward = 1`, plus IPv6 forwarding (and `accept_ra = 2` on the public interface) when IPv6 is on |
| `/etc/systemd/system/wg-quick@wg0.service.d/` | start `wg0` after `warp` |
| `/etc/systemd/system/wg-tools-warp-watchdog.{service,timer}` | WARP watchdog (runs `wgt watchdog warp` every 30s) |
| `/etc/wireguard/exits.db` | jumps: `code index label` (in file names such as this, "exit" means a jump, for historical reasons) |
| `/etc/wireguard/exits.routes` | [routes-only jumps](#jumps): `code cidr[,cidr]` (a jump not listed carries all its configs' traffic) |
| `/etc/wireguard/exits/<code>.proton.conf`, `exits/<code>/` | a jump file as given (from anywhere; the file name is historical) and its own WARP account |
| `/etc/wireguard/px-<code>.conf`, `wx-<code>.conf` | a jump's tunnel and the WARP tunnel inside it |
| `/etc/systemd/system/wg-tools-exit-watchdog.{service,timer}` | jump watchdog (runs `wgt watchdog exits` every 10s: jumps up on demand) |
| `/etc/systemd/system/wg-tools-device-watchdog.{service,timer}` | device watchdog (runs `wgt watchdog devices` every 10s: static addresses follow the config in use; restarts wg0 if its routing rules have gone, at most every 5 minutes) |
| `/usr/local/sbin/wgt` | link to the checkout's `bin/wgt` |
| `/var/log/wireguard-tools.log`, `.1`, `.2.gz` ... | the [history](#history-what-changed-when-and-who-did-it): one line per change (time, what, who), mode 600 |
| `/etc/logrotate.d/wireguard-tools` | rotates the history monthly, keeping `HISTORY_MONTHS` |

Secrets are mode 600 in 700 directories. Before a file is changed (not
`wg-tools.state`), a timestamped copy goes to `/var/backups/wireguard-tools/files/<its path>` (e.g.
`files/etc/wireguard/clients.db.<date>.bak`); `rollback` restores the
originals. Each file keeps its original plus the 5 newest copies, and
`wgt backup` keeps the 10 newest archives.

## Development

[DEVELOPING.md](DEVELOPING.md) has the module map, the conventions, how to run the
tests and how to edit the templates.
