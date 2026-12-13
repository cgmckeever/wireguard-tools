# wireguard-tools reference

The reference parts of [README.md](../README.md): read when you need them, not to get started.

- [Setup's settings](#settings), [its prompts](#prompts) and [what setup does](#what-setup-does)
- [Restoring from a backup by hand](#restoring-from-a-backup-by-hand)
- [How it works](#how-it-works): interfaces, routing, [files](#files); every address range is in [NETWORKS.md](../NETWORKS.md)

## Setup

### Settings

All optional. They're saved in `/etc/wireguard/wg-tools.state`, so re-runs and
`wgt client` commands reuse them. Each can also be set as an environment variable
(flag > env > saved > default), except `--location` and `--server-number`, which are
flags only. Only `wgt setup` and `wgt restore` take the settings (and `wgt client` takes
`--allowed-ips`); other commands refuse them.

| Flag | Env | Default | What it sets |
|------|-----|---------|--------------|
| `--name <name>` | `SERVER_NAME` | short hostname | server name; config files are `<name>.<config>.conf` |
| `--port <port>` | `WG_PORT` | `51820` | UDP port devices connect to |
| `--endpoint <host-or-ip>` | `ENDPOINT` | detected public IPv4 | address written into configs (a hostname lets you move servers without re-sending configs) |
| `--location "<place>"` | | its city, looked up once (ipinfo.io) | where the WireGuard Server is, shown as `host:<place>` in client lists |
| `--dns <ip>` | `WG_DNS` | `1.1.1.1` | DNS server given to devices |
| `--allowed-ips <cidrs>` | `CLIENT_ALLOWED_IPS` | `0.0.0.0/0, ::/0` (all traffic) | which traffic a device sends through the tunnel, for new configs (or per config with `add`/`rotate`). Use your subnets (`"10.4.5.0/24, fd…::/64"`) to send only VPN traffic ([split tunnels](../README.md#split-tunnels)) |
| `--subnet <cidr>` | `WG_SUBNET` | random `10.<200-255>.<200-255>.0/24` | devices' IPv4 network, /16 to /30 (server is `.1`) |
| `--server-number <n>` | | asked on a first setup (`254` offered); none unattended | the server's number, 1-254: its device network is `10.9.<n>.0/24`, itself `10.9.<n>.1` ([server numbers](../README.md#server-numbers)). Given once: a first setup, or a server with none; `wgt number <n>` changes it |
| `--subnet6 <cidr>` | `WG_SUBNET6` | random `fd…::/64` | devices' IPv6 network; `off` disables IPv6 for devices |
| `--mtu <bytes>` | `WG_MTU` | `1280` | tunnel MTU for server and devices (1280 minimum, at most `--warp-mtu`) |
| `--history-months <n>` | `HISTORY_MONTHS` | `12` | how many months of [history](../README.md#history-what-changed-when-and-who-did-it) to keep, 1 to 120 |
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

### Prompts

The first setup asks for the client subnet, offering a random
`10.<200-255>.<200-255>.0/24` that doesn't overlap a route the server already has
(`Client subnet [10.214.237.0/24]:`; Enter takes it). `--subnet` sets your own
instead; `--yes` or `--dry-run` skip the question and take the offer.

It then asks for the server's number (`Server number, for its device network
10.9.<number>.0/24 (1-254; ...) [254]:`; Enter takes 254, `none` leaves it without
static addresses). `--server-number` gives it instead; `--yes` or `--dry-run`
without it leave the server with no number. `wgt-ctl init` always passes one.

Each run lists the settings and where each came from (flag, env, entered,
saved, default, detected, random), shows what changed since the last setup,
and asks `Continue?` (`1) yes`, `2) no`; Enter takes yes) before changing anything. `--yes` skips the
step-by-step prompts but not this final question in a terminal. With no terminal
(a script), setup needs `--yes` and doesn't ask; `--dry-run` shows the settings
without asking, then each change it would make.

If the server name (`--name`) differs from the machine's hostname, setup then
asks `Update hostname <current> to <name>?` (`1) yes`, `2) no`; Enter takes yes). Yes sets it with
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

### What setup does

Setup runs in two stages:

1. **WARP tunnel:** installs `wgcf` (an unofficial command-line client for
   WARP), registers a free WARP account, brings up the `warp` interface and
   tests it. (Registration refused? See
   [Register WARP on another machine](../TROUBLESHOOTING.md#register-warp-on-another-machine).)
2. **WireGuard server:** creates `wg0` with server keys, NAT for both ways out
   (WARP and the public interface), forwarding and systemd units, plus the
   [watchdogs](#how-it-works). Jumps, if any, get their tunnel files refreshed.
   Static addresses and groups are applied last, because restarting `wg0` empties
   their chains.

If WARP can't be set up (wgcf can't be fetched, registration is refused, its unit
won't start, its tests fail), setup warns and still finishes: plain configs work,
`warp.` ones are blocked until it does; fix it and re-run setup. A wgcf checksum
mismatch (or published checksums that don't list the binary: pin one with
`WGCF_SHA256`) or a changed default route (`default route changed` in [Troubleshooting](../TROUBLESHOOTING.md)) does stop setup.

## Restoring from a backup by hand

With `wgt-ctl`, [`move`](../README.md#moving-or-rebuilding-a-server) does all of this. By
hand:

```bash
# old server
wgt backup
wgt rollback   # keys kept; devices are down from here (both can't run at once: shared WARP accounts, jump keys)

# your machine: fetch it, then put it on the new server (or use wormhole send/receive)
scp 'root@<old>:/var/backups/wireguard-tools/wireguard-tools.*.tar.gz' .
scp wireguard-tools.<host>.<date>.tar.gz root@<new>:

# new server: install and clone only (the first two lines of the README's "On the server itself"), do NOT run setup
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
listed for re-sending, as for any [endpoint change](../README.md#changing-a-setting). With a
[hostname endpoint](../README.md#changing-a-setting), devices need nothing.

Setup checks the restored subnet against this host's routes. If it overlaps one,
setup stops with the files restored: run `/opt/wireguard-tools/bin/wgt setup --subnet
<free subnet>` (configs move; re-send them), or pass `--subnet` to `restore` up
front. The location is looked up again for the new machine (or pass `--location`).

## How it works

Reference: what setup builds on the server. You don't need this to use the
tools. Every address range the tools use (the server's subnets, each server's
device network `10.9.S.0/24`, tunnel-puck's links and LAN maps) is in [NETWORKS.md](../NETWORKS.md).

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
[static address](../README.md#static-device-addresses) is only a forward. `wg0` also holds
`10.9.S.1/24`, S being the server's number (a server set up before numbers: 8, until it's
given one). Two NAT chains do the rest: `WGT-DEVICES` sends each static
address to the config in use, and `WGT-DEVICE-SRC` shows a sender as its own
static address. `wg0`'s `PostUp` creates them and what leads to them; the rules
inside them belong to `wgt watchdog devices`. A rule at priority 9300 makes a static address with no config in
use unreachable, so its packets never leave through a way out. Each client config
has a `# device-network:` line naming this network, for tools that read configs:
wireguard-tunnels adds it to the tunnels it narrows for WARP, and an OpenWrt router
lets ssh and ping in from it. A server with no number has none of this: no
`10.9.S.1`, no NAT chains, no 9300 rule and no `# device-network:` line (the
filter chains, groups, stay).

**A number change** (`wgt number <n>`) is setup with the new number: `wg0`
restarts on the new network (the old address and rules are gone with the old
`PostDown`), each config's `# device-network:` line is rewritten, and the configs
whose line changed are listed in `clients.resend` until they're handed out again
(`show --qr`, `share`, `rotate`, or `wgt client sent`, which `wgt-ctl sync` runs
for the copies it fetches). `wgt test` and `summary` list them.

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
`AllowedIPs` include `::/0` by default (a [split tunnel](../README.md#split-tunnels)'s may not), so their IPv6 can't bypass the tunnel.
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
| `/etc/wireguard/clients.resend` | configs whose `# device-network:` line changed (a server number change), until they're handed out again |
| `/etc/wireguard/devices.db` | each device's static number and groups: `device number [group,group]` |
| `/etc/wireguard/psk/<name>.psk` | per-config preshared keys |
| `/etc/wireguard/clients/<server>.<name>.conf` | config files (each one's private key is kept only here, in change copies and in backup archives, and with `wgt-ctl` in `~/wg-tunnels`) |
| `/etc/wireguard/wg-tools.state` | saved settings (including the location and `SERVER_NUMBER`), recorded default route |
| `/etc/wireguard/wg-tools.backups` | each changed file's original, for `rollback` |
| `/usr/local/bin/wgcf` | the WARP client |
| `/etc/systemd/networkd.conf.d/99-wg-tools.conf` | keeps systemd-networkd from removing wg0's routing rules and routes when it restarts (an upgrade can restart it; without them `warp.*` and jump configs would leave straight out) |
| `/etc/sysctl.d/99-wg.conf` | `net.ipv4.ip_forward = 1`, plus IPv6 forwarding (and `accept_ra = 2` on the public interface) when IPv6 is on |
| `/etc/systemd/system/wg-quick@wg0.service.d/` | start `wg0` after `warp` |
| `/etc/systemd/system/wg-tools-warp-watchdog.{service,timer}` | WARP watchdog (runs `wgt watchdog warp` every 30s) |
| `/etc/wireguard/exits.db` | jumps: `code index provider place` (provider one word, `-` for none; a file from before providers, `code index label`, is read as README's Jumps says and rewritten by setup) (in file names such as this, "exit" means a jump, for historical reasons) |
| `/etc/wireguard/exits.routes` | [routes-only jumps](../README.md#jumps): `code cidr[,cidr]` (a jump not listed carries all its configs' traffic) |
| `/etc/wireguard/exits/<code>.proton.conf`, `exits/<code>/` | a jump file as given (from anywhere; the file name is historical) and its own WARP account |
| `/etc/wireguard/px-<code>.conf`, `wx-<code>.conf` | a jump's tunnel and the WARP tunnel inside it |
| `/etc/systemd/system/wg-tools-exit-watchdog.{service,timer}` | jump watchdog (runs `wgt watchdog exits` every 10s: jumps up on demand) |
| `/etc/systemd/system/wg-tools-device-watchdog.{service,timer}` | device watchdog (runs `wgt watchdog devices` every 10s: static addresses follow the config in use; restarts wg0 if its routing rules have gone, at most every 5 minutes) |
| `/usr/local/sbin/wgt` | link to the checkout's `bin/wgt` |
| `/var/log/wireguard-tools.log`, `.1`, `.2.gz` ... | the [history](../README.md#history-what-changed-when-and-who-did-it): one line per change (time, what, who), mode 600 |
| `/etc/logrotate.d/wireguard-tools` | rotates the history monthly, keeping `HISTORY_MONTHS` |

Secrets are mode 600 in 700 directories. Before a file is changed (not
`wg-tools.state`), a timestamped copy goes to `/var/backups/wireguard-tools/files/<its path>` (e.g.
`files/etc/wireguard/clients.db.<date>.bak`); `rollback` restores the
originals. Each file keeps its original plus the 5 newest copies, and
`wgt backup` keeps the 10 newest archives.
