# Tunnel Puck: a Small Computer or Router as a Residential Exit

Put a **puck** on a friend's home network, either a small single-board computer (SBC)
running Debian, like a Raspberry Pi, or a travel router running OpenWrt
([An OpenWrt Puck](#an-openwrt-puck)), and chosen clients of your WireGuard gateway get,
through it:

- **a residential exit:** the internet **from the friend's home IP**
  ([2.2](#22-device-configs));
- **remote access to the friend's home network:** their NAS, printer or
  router's page, while the client's internet stays on your gateway
  ([2.3](#23-optional-access-mode));
- **or both:** the friend's IP and their home network ([2.3](#23-optional-access-mode)).

The friend only plugs in power and an ethernet cable (or the puck joins their
Wi-Fi): no router settings, no open ports. If the link drops, the traffic meant for the puck stops: it never
leaves from your gateway's IP instead. You reach the puck from afar through its
link, or through an optional emergency door (SSH over Cloudflare) when the link
is down.

```
client ──WireGuard──▶ your gateway ──WireGuard link──▶ puck at the friend's ──▶ internet, and/or their home network
                                      ▲ the puck dials out and keeps it open, so the friend's NAT doesn't matter
```

You build and test everything at home; at drop-off the puck only needs power
and a network (Wi-Fi or ethernet).
One puck can serve several gateways, each over its own link
([One puck, several gateways](#one-puck-several-gateways)).

Already set up? [Day to Day](#day-to-day) has the everyday commands.

## Two Choices Along the Way

- **Routing, for each gateway:** how the gateway sends clients into the puck,
  tunnel-puck's own rules (`tpk`) or a wgt jump (`wgt`). Chosen when you add
  the gateway ([2.1](#21-add-a-gateway-computer)).
- **An emergency door (optional, recommended):** SSH to the puck through
  Cloudflare when its links are down ([1.2b](#12b-optional-the-emergency-door-cloudflare-browser)).

## How It Works

Your clients still connect to your gateway. The ones you choose get a config of
their own (with `wgt`), or have their address listed in `CLIENT_IPS` (with
`tpk`). The gateway sends their traffic down a link the puck keeps open, and the
puck sends it out under the friend's IP, or into their home network.

**Where each tunnel starts and ends, and who sees the traffic.** With `wgt` routing:

```
client ══[1]══▶ gateway wg0 ─ plain ─▶ gateway ══[2 inside 3]══▶ puck wgpk_dengar → wgpke_dengar ─ plain ─▶ friend's ISP ──▶ sites
  [1] the client's config: client ↔ gateway
  [2] the jump: a reverse tunnel ("rtun") from the gateway's px-<code> into the puck's wgpke_<gateway>
  [3] the link: gateway wgpk_<puck> ↔ puck wgpk_<gateway>, dialled by the puck
```

For remote access alone, [2] ends at the puck's `wgpkl_<gateway>`, and the puck
sends the traffic to the friend's home network, never the internet; the
client's internet leaves from the gateway, as without the puck.

| Where | Sees the traffic in the clear? |
|---|---|
| the client's own network, its ISP | no: only [1], encrypted, to the gateway |
| **the gateway** | **yes**: it unwraps [1] and wraps the traffic again for the puck, as any VPN server would |
| between the gateway and the puck, the friend's router | no: [2] inside [3], encrypted twice |
| **the puck** | **yes**: it unwraps [3] then [2], and sends the traffic out |
| **the friend's ISP, and the sites** | **yes**, as for any traffic from that home (HTTPS still hides the content) |

With `tpk` there's no [2]: the gateway routes the listed clients straight into the
link, so it's [1], then [3] alone. Who sees what is the same.

To keep the traffic from the gateway too, the client would have to wrap it
itself, a puck tunnel inside its gateway tunnel, as
[wireguard-tunnels](https://github.com/cgmckeever/wireguard-tunnels)' warped
tunnels do with WARP. tunnel-puck doesn't do that. Phones would need
[sing-box](https://sing-box.sagernet.org) for it, and a Mac wireguard-tunnels,
sing-box or two `wg-quick` configs.

## Status

Tested on a Raspberry Pi 2 v1.1 (32-bit Raspberry Pi OS Bookworm), and with OpenWrt
25.12 on a TP-Link TL-WR902AC v3 (one port) and a GL.iNet GL-AR300M16 (two ports, also a
wrt router), all with `TPK_ROUTING=wgt` against a test gateway. Phases 1
and 2 ran from a fresh image, and an iPhone on cellular came out with the
puck's home IP. Unplugged and moved behind a travel router, the puck came back
on its own and was reached through the link. The same puck then served a
second gateway alongside the first, each with its own link and jump, and the
iPhone went through both.

What the automated tests check, without hands: [What the Tests Cover](#what-the-tests-cover).

**Not yet signed off by hand:** [phase 3](#phase-3-finalize-and-validate-connectivity) as
written, on a hotspot with a client: the DNS leak test, the link-down tests (5–8), the
LAN test (9) and the power cut. `tpk` routing and the Cloudflare door haven't been run
at all.

Run it first on a gateway nobody else depends on.

## Installation Success

[Phase 3](#phase-3-finalize-and-validate-connectivity)'s table in
[3.2](#32-the-away-from-home-simulated-test-hands-then-computer-and-client) tests each of
these:

1. A chosen client's public IP (`curl https://ifconfig.me`) is the residential
   (or other) IP of the network where the tunnel-puck sits (3.2 test 2; test 4 keeps
   IPv6 from leaking past it).
2. Its DNS lookups also leave from that IP (test 3).
3. When the link is down, that client gets no connection at all. It never
   falls back to the gateway's IP (tests 5–8).
4. Nothing from the tunnel reaches devices on the friend's LAN, unless you
   turn that on ([Access Mode (2.3)](#23-optional-access-mode)) (test 9).
5. The gateway's other clients, the ones not sent to the puck, still go out through
   the gateway as before (test 10).
6. You can reach the puck remotely (tests 1 and 6).

## What You Need

- **A puck,** of either kind, both first-class: **a Debian single-board computer**
  (a Raspberry Pi is the usual one) or **an OpenWrt router**
  ([An OpenWrt Puck](#an-openwrt-puck)). The Debian kind is a small single-board
  computer with wired ethernet, its storage (an SSD, or an SD card) and a power supply.
  What tunnel-puck needs from it:
  - **Debian Bookworm or later**, or a Debian-based OS like Raspberry Pi OS,
    with systemd and **NetworkManager** (it moves the exit when the network
    changes, and keeps the Wi-Fi list);
  - `apt`, and packages it installs as it goes: WireGuard, `iptables`,
    `unbound`, `unattended-upgrades`, and with the emergency door,
    `cloudflared`;
  - ssh with your public key, and `sudo` without a password for its user;
  - a hardware watchdog (`/dev/watchdog`) is used when there is one.

  **An OpenWrt router** needs none of that list: its own is in
  [An OpenWrt Puck](#an-openwrt-puck).

  **For the Debian kind, the steps below use a Raspberry Pi** (an OpenWrt puck's own
  steps are marked **OpenWrt** in each phase): Raspberry Pi Imager and Raspberry Pi OS
  Lite (64-bit), Bookworm or later. Another board
  that meets the list above should work, but hasn't been tried; flash its
  Debian image your usual way instead of 1.1.

  **Which Raspberry Pi:** a 3 or later with ethernet (3B, 3B+, 4 or 5). A 4 or
  5 is fastest; on a 3, its 100–300 Mbit/s ethernet is the ceiling, though the
  friend's upload speed usually is anyway. A **Pi 2** works for testing, and
  may be enough for light use: phases 1 and 2 have run on an original one
  (v1.1). It has no Wi-Fi and boots from an SD card. The v1.1 needs the 32-bit
  Lite image; check that `cloudflared` installs on it before relying on the
  emergency door. Measured on it (Mbit/s, each way):

  | Path | On the home router | Behind a travel router |
  |---|---|---|
  | the link alone (one layer of WireGuard) | about 87 | 57–68 |
  | a `wgt` client's path (the jump inside the link: two layers) | 65–68 | 42–66 |
- **A WireGuard gateway:** an internet-reachable WireGuard server that you
  control, the one your clients connect to: a VPS or other cloud machine with a
  public IP (with `TPK_ROUTING=wgt`, one running wgt from this repo). Linux,
  with `wg-quick`, `iptables` and systemd (Debian and Ubuntu have all three),
  and root ssh (or passwordless `sudo`).
- **Your computer** (macOS or Linux) with `ssh` and `python3`, and this whole
  repository: `tpk-ctl` finds `~/wg-tunnels` with wireguard-tools' own code,
  whatever the routing.
- **For the emergency door:** a domain whose DNS is on Cloudflare, a Cloudflare
  Zero Trust account (free; signing up may ask for a card), and `cloudflared`
  on your computer (macOS: `brew install cloudflared`).

## An OpenWrt Puck

A travel router running OpenWrt can be the puck instead: tested on a TP-Link
TL-WR902AC v3 (one port; 8 MB flash, 64 MB RAM) and a GL.iNet GL-AR300M16 (two ports),
with OpenWrt 25.12. `tpk-ctl` asks the
puck which it is and sends it its own scripts, so the steps below are the same,
with these differences:

- **What it needs:** OpenWrt 22.03 or later (fw4), about 400 KB of free flash,
  and root ssh with your key. `init` installs WireGuard, Travelmate and curl
  with the router's own package manager (apk or opkg), and with LuCI its
  pages for WireGuard and Travelmate.
- **`TPK_ROUTING="wgt"` only:** `tpk` routing needs the DNS resolver, which an
  OpenWrt puck doesn't have yet.
- **No emergency door:** cloudflared is too big for most routers, so leave
  `SSH_CLOUDFLARE` empty.
- **No automatic updates:** a new OpenWrt release is a reflash; procd already
  runs the hardware watchdog.
- **A one-port router's port starts as the router's LAN.** Keep it that way while you
  build it at home, reaching it over the cable. Before drop-off, if the friend has a free
  port, move it to be the uplink ([4.1](#41-network-connectivity-computer)).

  A router with a wan port of its own (a GL.iNet GL-AR300M16) needs none of that: plug
  the friend's router into its wan port. With a Wi-Fi uplink instead, `port lan` makes
  the wan port a second LAN port; it refuses while that port is the uplink. `port wan`
  makes it the uplink again, as it was. `check` and the Tunnel Puck page say which kind
  of router it is, and the page has the button.
- **Wi-Fi through Travelmate,** from the box's one `wifi.conf`: a station the router
  already has for a listed network is used as it is, Travelmate's own entries for
  anything else are switched off while the list is in charge, and `wifi remove all`
  puts the router's own as they were (not after a `wifi edit` sync: that keeps in
  `wifi.conf` the ones you chose and deletes the router's entries, notes and all; the rules:
  [Appliances](../README.md#in-the-store)). While the router has stations of its own,
  `wifi add`, `wifi sync` and `wifi on`/`off` ask first.
- **A page in LuCI,** Services > **Tunnel Puck**: status and on/off switches for the puck
  and each gateway ([The Tunnel Puck Page](#the-tunnel-puck-page-openwrt)).
- **The same OpenWrt code as wrt:** packages, the clock, netifd's WireGuard and
  Travelmate's Wi-Fi are `appliances/routers/openwrt/scripts/openwrt-lib.sh`, which
  `wrt-ctl` (an OpenWrt router's WireGuard routing,
  [routers/openwrt/README.md](../routers/openwrt/README.md)) uses too.
- **It can also be a wrt router** (its LAN through a tunnel, with a kill switch): wrt's
  routes are for the router's LAN only, so they never take the puck's link or its
  clients' traffic, and the kill switch doesn't stop them. Both tools sync the box's one
  `wifi.conf` to the same result. See [A Router That's Also a Tunnel
  Puck](../routers/openwrt/README.md#a-router-thats-also-a-tunnel-puck).
- **It changes only what's its own,** by name: its interfaces (`wgpk_<gateway>`,
  `wgpke_<gateway>`, ...), uci sections named `tpk_*`, the box's Wi-Fi (`owrt_*` and
  `/etc/owrt/`, shared with wrt), and an uplink network it makes goes into the router's
  wan zone; and the box's hostname, at `init`. `check` shows what's on the router, and anything
  that would clash.

**Flash it** clean, with the current stable release's sysupgrade image and the
settings not kept (`sysupgrade -n`), then set a root password and add your ssh
key. Two things to watch:

- A fresh OpenWrt is at `192.168.1.1`. If your home network is too, reach the
  router over the cable at its IPv6 link-local address instead:
  `ssh root@fe80::<its address>%<your ethernet interface>`.
- Give its LAN a prefix: `uci set network.lan.ipaddr=<address>/24; uci commit network;
  reload_config`. A bare address leaves the LAN a /32, with no DHCP. Your session
  drops: reconnect at the new address.

Then in [1.2a](#12a-fill-in-the-settings) `SSH_LAN` is `root@<its LAN address>`.

## How to Read This

- **One command does the work:** `bin/tpk-ctl`, run on your computer from the
  checkout's top folder (as every command here is written). It ssh-es to the puck and the
  gateway and runs `puck.sh` there, and on the gateway `wgt gateway`. `bin/tpk-ctl` with no arguments, at a
  terminal, opens a menu ([Commands](#commands)); `bin/tpk-ctl help` lists its commands.
- **Each puck has a name, `<puck>`:** it's an appliance, and its settings live outside
  this repo, in `~/wg-tunnels/fleet/appliances/<puck>/puck/` (`$WG_CONFIG_HOME`, the
  folder wireguard-tools and wireguard-tunnels share): `puck.conf`, and one
  `gateways/<gateway>.conf` for each gateway it serves (`<gateway>`). Its Wi-Fi list is
  the box's, `fleet/appliances/<puck>/wifi.conf` ([appliances](../README.md)). Commands take the name first,
  `bin/tpk-ctl mom test`, or `mom.dengar` for one gateway. Leave it out, as
  the steps below do, and `tpk-ctl` uses the only puck (and gateway) there is,
  or with several asks which (`TPK_PUCK=<puck>` and `TPK_GATEWAY=<gateway>` set the
  defaults). It always says which it chose. More than one: see
  [One gateway serving several tunnel pucks](#one-gateway-serving-several-tunnel-pucks) and
  [One puck, several gateways](#one-puck-several-gateways).
- **A setting's name stands for its value:** `ssh SSH_LAN` means
  `ssh pi@tunnel-puck.local` (on an OpenWrt puck, `ssh root@<its LAN address>`).
- **Both kinds of puck:** a step for one kind only says so (**Debian/Pi** or
  **OpenWrt**); an unmarked step is for both.
- **The examples** use a puck called `mom` on the gateway `dengar`, a second gateway
  `ig88`, and a second puck `home`.
- **Every step ends with a Check.** Don't go on until it passes.
- **Safe to repeat:** every command can run again. Files change only when they
  must, and keys are kept. `TPK_DRY_RUN=1 bin/tpk-ctl <command>` shows
  what would run without changing anything.
- **Markers** say where a step happens:

| Marker | Where |
|---|---|
| **[Computer]** | your machine, in the checkout's top folder |
| **[Puck]** | a shell on the puck |
| **[Gateway]** | a root shell on the gateway |
| **[client]** | a device connected to the gateway |
| **[Browser]** | the Cloudflare dashboard |
| **[Hands]** | something physical: flashing, plugging in, a phone hotspot |

---

# Phase 1: Puck Config

**AI agents:** read the [Rules of AI Engagement](AI-RULES.md) before step 1.1.

## 1.1 Flash the Puck **[Hands]**

Flash the kind of puck you have. From 1.2 on the steps are the same for both, with the
differences marked.

**Debian/Pi:** with Raspberry Pi Imager, write the OS from
[What you need](#what-you-need). (Another board: its Debian image, set up the
same way.) In Imager's settings: a hostname and user (say `tunnel-puck` and `pi`; they become
`SSH_LAN` in [1.2a](#12a-fill-in-the-settings)), and **SSH with your public
key only** (passwords off). Leave Wi-Fi out: step
[4.1](#41-network-connectivity-computer) handles it. Boot the puck at
home, on ethernet.

**OpenWrt router:** flash it clean, set a root password, add your ssh key and give its
LAN a prefix, as the *Flash it* part of [An OpenWrt Puck](#an-openwrt-puck) says. Cable your
computer straight to its LAN port; its internet comes from your home Wi-Fi (`wifi.conf`,
joined by `init`; a one-port router's port stays its LAN until
[4.1](#41-network-connectivity-computer)). There's no Imager and no `.local`
name: you reach it at its LAN address.

**Check [Computer]:** with no password prompt, `ssh pi@tunnel-puck.local true`
(Debian/Pi: your user and hostname) or `ssh root@<its LAN address> true` (OpenWrt) works.

## 1.2 Set Up the Puck **[Computer]**

Three parts, in this order: the settings, the emergency door if you want one
(its token is a setting, and `init` installs it), then the check and `init`.

### 1.2a Fill in the Settings

Each puck gets a folder named for it, `~/wg-tunnels/fleet/appliances/<puck>/puck/`, with
its settings file `puck.conf` (folders 700, files 600; nothing goes in this repo). `new`
asks for the name, makes the file from the template, and offers a Wi-Fi list too
([4.1](#41-network-connectivity-computer)).

The name is `a-z`, `0-9` and `-`, starting with a letter, up to 32 characters, and not one
of tpk-ctl's command words (nor `help`, `list` or `menu`). The puck also goes by it on its
links (its interface on each gateway is `wgpk_<name>`), where it can be 10 characters at
most. For a longer name, `tpk-ctl` asks once for a shorter one (Enter takes the first 10)
and saves it as `PUCK_NAME` in `puck.conf`. You still type the box's own name in commands.

This file holds the puck's own settings; each gateway it serves gets its own file in
[2.1](#21-add-a-gateway-computer).

```sh
bin/tpk-ctl new           # or: bin/tpk-ctl new mom [--wifi]
```

Fill it in (each line has a comment):

| Setting | When | What to put |
|---|---|---|
| `SSH_LAN` | always | `user@hostname` for the puck on your home network: the ones you chose in [1.1](#11-flash-the-puck-hands) (`pi@tunnel-puck.local`; on OpenWrt `root@<its LAN address>`) |
| `SSH_CLOUDFLARE` | emergency door | an SSH hostname on your Cloudflare domain (`ssh.puck.example.com`). Empty: no door, skip [1.2b](#12b-optional-the-emergency-door-cloudflare-browser) |
| `CF_TOKEN_FILE` | emergency door | where you'll save the tunnel token in [1.2b](#12b-optional-the-emergency-door-cloudflare-browser) (the default is fine) |

### 1.2b [Optional] The Emergency Door: Cloudflare **[Browser]**

**OpenWrt: skip this step.** An OpenWrt puck has no emergency door (cloudflared is too big
for most routers), so leave `SSH_CLOUDFLARE` empty. Instead, put the link on UDP 443, which
networks rarely block: after `gateway add` in 2.1, set `PUCK_PORT="443"` in that gateway's
file and run `bin/tpk-ctl link` again.

**Recommended on Debian/Pi.** Normally you reach the puck through a gateway, over its link
(with several gateways, any of them). That fails exactly when the links are down
(a blocked port, a changed gateway IP, a bad change). A Cloudflare Tunnel gives
SSH to the puck that doesn't need the link. It costs a domain on Cloudflare
(about $10–15 a year; the rest is free), and this step. Without it, a dead link
means the friend power-cycles the puck, or you take it home. If you skip it, put
the link on UDP 443, which networks rarely block: after `gateway add` in 2.1, set
`PUCK_PORT="443"` in that gateway's file and run `bin/tpk-ctl link` again.

In Cloudflare Zero Trust (`one.dash.cloudflare.com`). Cloudflare renames these
menus now and then; follow the nearest match.

1. **Networks → Tunnels → Create a tunnel**, type **Cloudflared**, name
   `tunnel-puck`. The install page shows a command with a long **token** in it.
   Save the token alone to `CF_TOKEN_FILE` **[Computer]**:

   ```sh
   mkdir -p ~/.config/tunnel-puck
   install -m 600 /dev/stdin ~/.config/tunnel-puck/cloudflared.token   # paste the token, then Ctrl-D
   ```

   Don't run the dashboard's install command: [1.2c](#12c-check-and-init) does that.
2. On the tunnel's **Public Hostname** tab (or **Published application
   routes**): add `SSH_CLOUDFLARE`, type `SSH`, URL `localhost:22`.
3. **Access → Applications → Add an application → Self-hosted**, for
   `SSH_CLOUDFLARE`, with one **Allow** policy: *Emails* = your email.

### 1.2c Check and Init

```sh
bin/tpk-ctl config        # the settings: ends with "settings look complete"
bin/tpk-ctl check         # reads only: what's on the puck, and anything that would clash
bin/tpk-ctl init          # Debian/Pi: updates, security updates, watchdog, cloudflared (OpenWrt: below)
bin/tpk-ctl reboot        # Debian/Pi only, once, so the hardware watchdog starts
bin/tpk-ctl ssh-config install   # Debian/Pi, emergency door only: so your own ssh reaches it
```

`ssh-config install` is optional, and only for the emergency door.
`tpk-ctl` already reaches the puck through Cloudflare on its own, with no
setup. Install it if you also want to type `ssh SSH_CLOUDFLARE` yourself, like
any other host. It:

- writes an ssh entry for each puck's door to
  `~/.config/tunnel-puck/ssh_config` (rewritten each time it runs);
- adds one `Include` line for that file at the top of `~/.ssh/config`, after
  backing it up, and changes nothing else there.

To see the entry without changing anything: `bin/tpk-ctl ssh-config`.

**OpenWrt:** `init` sets the hostname to the box's folder name and, with no uplink yet and a
`wifi.conf`, first joins the list's first network (not a `!` one) so it can download; it
installs WireGuard, Travelmate and curl instead, then, if netifd doesn't have WireGuard
yet, restarts the router's network once (its network daemon loads WireGuard only when it
starts): the session pauses, and the router is back in about 30
seconds. No `reboot` is needed there.

**Both:** `init` ends by setting up [pucknet](../pucknet/README.md), the link to your other
boxes when one is cabled into another (a puck set up before it: `tpk-ctl <puck> pucknet`
once).

**Check:** `check` says `nothing on the puck clashes with tunnel-puck` (then notes the box in its `README.md`). `config` ends with `settings look complete` and, with the emergency door, prints no note about `CF_TOKEN_FILE`. `init` ends with `init done`, and on Debian/Pi `reboot` ends with `<puck> is back`. With the emergency door: the dashboard shows the tunnel
**Healthy**, and `ssh SSH_CLOUDFLARE` opens a browser login once **[Browser]**,
then a shell.

---

# Phase 2: Tunnel Config

The puck stays at home for this phase.

## 2.1 Add a Gateway **[Computer]**

**Choose the routing:** how this gateway sends clients into the puck. Pick the
row that matches it:

| Your gateway | Set | What you get |
|---|---|---|
| any WireGuard server | `TPK_ROUTING="tpk"`, with `GATEWAY_SSH` and `GATEWAY_HOST` | tunnel-puck's own rules on the gateway. You make the clients' configs yourself on the gateway and list their addresses in `CLIENT_IPS` ([2.2](#22-device-configs)) |
| runs **wgt** (the wireguard-tools in this repository) | `TPK_ROUTING="wgt"`, with `WGT_SERVER` (its name in `bin/wgt-ctl list`) | the puck becomes a wgt **jump**: an extra way out on a wgt server, which a client config named `<code>.<device>` uses instead of the gateway's own. Everything on the gateway goes through `wgt-ctl`, and `tpk-ctl client` makes each device its config, delivered to `~/wg-tunnels` |

For a gateway named as in `bin/wgt-ctl list`, `gateway add` below fills these in for you.

```sh
bin/tpk-ctl gateway add dengar      # asks before it changes the gateway
```

`gateway add` makes the gateway's settings file, `~/wg-tunnels/fleet/appliances/<puck>/puck/gateways/<gateway>.conf`, from
`appliances/tunnel-puck/examples/puck.gateway.conf.example`:

- **A server in `bin/wgt-ctl list`** (here `dengar`) gets `TPK_ROUTING="wgt"`
  and `WGT_SERVER` filled in, and `gateway add` carries on at once.
- **Any other name** gets a `tpk` file and stops: fill in the `tpk` settings
  below, then run `gateway add` again. (For a wgt server under another name, set
  `TPK_ROUTING="wgt"` and `WGT_SERVER` instead.)

Then:

- **It builds the link** at both ends, swapping the keys for you: `wgpk_<puck>`
  on the gateway, `wgpk_<gateway>` on the puck.
- **Then the exit.** With `tpk`: the routing and kill switch for `CLIENT_IPS`
  on the gateway, and a DNS resolver on the puck. With `wgt`: a **reverse tunnel
  (rtun)** on the puck, `wgpke_<gateway>`, which the gateway reaches in through, added
  to wgt as jump `JUMP_CODE`.
- **Last, `test`** for that gateway. `link`, `exit` and `test` also run on their
  own; [Commands](#commands) lists what each does.
- **If a step fails,** fix what it says and run `gateway add` again: it picks up
  the settings file it made, and every step is safe to repeat.
- **For a second gateway,** run `gateway add` again with its name
  ([One puck, several gateways](#one-puck-several-gateways)).

The first `link` picks the link's subnet (`TPK_LINK`) and, if empty,
`PUCK_PORT`, from what's free on the gateway, and saves both in the gateway's settings
file. It's kept apart from the puck's links to other gateways, and from other pucks'
on the same gateway, and gives the jumps their ports and addresses
([Fixed values](#fixed-values)). The interfaces are named `wgpk`, tunnel-puck's, and
then the machine at the other end: on the puck the link to `dengar` is `wgpk_dengar`
and its jumps `wgpke_dengar` (egress), `wgpka_dengar` (egress + LAN), `wgpkl_dengar`
(LAN only) and `wgpkp_dengar` (the puck's own LAN); on the gateway the link to `mom` is `wgpk_mom`. `bin/tpk-ctl gateway`
lists them. A gateway's name is a-z and 0-9 (no `-`), starting with a letter, 9 characters at most, so they fit an interface
name; for a wgt server whose name doesn't fit, use a shorter one and set `WGT_SERVER`.

The gateway's settings (each line of the file has a comment):

| Setting | When | What to put |
|---|---|---|
| `TPK_ROUTING` | always | `tpk` or `wgt` |
| `PUCK_PORT` | optional | the link's UDP port on the gateway. Empty: `link` picks a free one and saves it. `443`, if free, is rarely filtered |
| `TPK_LINK` | leave empty | the link's subnet: `link` picks one and saves it. Never change it once set |
| `GATEWAY_SSH` | `tpk` | how ssh reaches the gateway (`root@gateway.example.com`) |
| `GATEWAY_HOST` | `tpk` | the gateway's public name or IP, which the puck dials |
| `CLIENT_IPS` | `tpk` | the IPv4 `Address` of each client config that should exit through the puck. Can wait until [2.2](#22-device-configs) |
| `CLIENT_IP6S` | `tpk`, if any | those clients' IPv6 addresses: they get blocked, since the link is IPv4 only |
| `WG_IF` | `tpk` | the gateway's WireGuard interface for your clients (`wg show interfaces`; usually `wg0`) |
| `WG_SUBNET` | `tpk` | leave empty (it means every subnet `WG_IF` is on) |
| `WGT_SERVER` | `wgt` | the gateway's name in `bin/wgt-ctl list`; its ssh target and address come from there. Empty: the file's `<gateway>` if wgt-ctl lists it, else `tpk-ctl` asks (or adds a new server) and saves it |
| `JUMP_CODE`, `JUMP_LABEL` | `wgt`, optional | the puck's jump on the gateway (wgt's codes are 2–6 of `a-z`, `0-9`, `-`) and a label for it (the place; the provider is `puck`), shown wherever the jump is as `<label> (puck)` (client lists, configs' `# exit:` line, a router's path); `exit` sets it again on a jump already there (`wgt jump label`). Empty: the puck's name on its links (`PUCK_NAME`, else the box's), the code shortened to 6 (`grandma`: `grandm`); `config` shows it. A code the gateway already uses for something else is refused |
| `JUMP_LAN` | `wgt`, optional | `yes`: a jump with the internet and the friend's LAN, for `client <device> --egress --lan` ([2.3](#23-optional-access-mode)), coded as the jump's with `-a` (`mom`: `mom-a`; `grandma`: `gran-a`) |
| `JUMP_LAN_CODE`, `JUMP_LAN_LABEL` | `wgt`, optional | name that jump yourself (this also turns it on); the label defaults to the jump's with ", egress + LAN" |
| `JUMP_LANONLY` | `wgt`, optional | `yes`: a jump with the friend's LAN only, the internet from the gateway, for `client <device> --lan` ([2.3](#23-optional-access-mode)), coded as the jump's with `-l` (`mom`: `mom-l`; `grandma`: `gran-l`) |
| `JUMP_LANONLY_CODE`, `JUMP_LANONLY_LABEL` | `wgt`, optional | name that jump yourself (this also turns it on); the label defaults to the jump's with ", LAN only" |
| `JUMP_PUCKLAN` | `wgt`, optional, OpenWrt | `yes`: a jump with the puck's own LAN only (the one it serves as a router), the internet from the gateway, for `client <device> --puck` ([The Puck's Own LAN](#the-pucks-own-lan)), coded as the jump's with `-p` (`fruit`: `frui-p`) |
| `JUMP_PUCKLAN_CODE`, `JUMP_PUCKLAN_LABEL` | `wgt`, optional | name that jump yourself (this also turns it on); the label defaults to the jump's with ", puck's LAN" |
| `JUMP_PUCKLAN_MAP` | `wgt`, optional | the addresses that LAN has to your devices: a private /24 (`192.168.101.0/24`: the puck's `10.20.30.x` is `192.168.101.x`). Empty: `10.101.n.0/24`. Two pucks on one gateway need different ones, and it must not overlap your devices' own LANs |

Among `gateway add`'s output with `wgt`, `wgt jump add` also tests the new jump and prints
`jump '<code>' works: ip=... warp=on`. That IP is **Cloudflare's, not your
home's**: wgt gives every jump its own WARP account (it registers one on the
gateway) and tests through it, for `warp.` configs. tunnel-puck's configs are made
without WARP, so they go out with your home IP; `tpk-ctl test`'s end-to-end
row is where you see that.

**Check:** `gateway add` ends with `all tests passed` (later, `bin/tpk-ctl
test` runs the same for every gateway), with handshakes on `wgpk_<gateway>` and
`wgpk_<puck>` and, with `wgt`, on `wgpke_<gateway>`. With `wgt` its
last row tests a client's way out end to end, with no device needed: wgt brings
the jump up and traces through it without WARP, and the IP it sees must be the
puck's own (`PASS  clients exit from the puck's network: <IP>`).


## 2.2 Device Configs

Each device that should reach the puck needs a WireGuard config. How you
make it depends on your routing.

### With `TPK_ROUTING=tpk`: By Hand **[Gateway]**, then **[Computer]**

tunnel-puck makes no client configs: you do, on your gateway, however you normally
make them. Then send them through the puck:

1. Make a client config for each device on the gateway (or pick existing ones).
2. Put each config's IPv4 `Address` in `CLIENT_IPS` (and any IPv6 address in
   `CLIENT_IP6S`) in that gateway's settings file, `~/wg-tunnels/fleet/appliances/<puck>/puck/gateways/<gateway>.conf`.
3. Run `bin/tpk-ctl link` again (`<puck>.<gateway> link` with several
   gateways): it adds the routing and the kill switch for them.

To add or remove a device later, edit `CLIENT_IPS` and run `link` again.

### With `TPK_ROUTING=wgt`: tpk-ctl Makes Them **[Computer]**

The puck is a wgt jump on the gateway, coded `JUMP_CODE` (`<code>` below), which is
the puck's name on its links (`PUCK_NAME`, else the box's) unless you set it. Each device gets a config named
`<code>.<device>` on the gateway, delivered to your computer as
`<server>.<code>.<device>.conf` (`<server>` is `WGT_SERVER`).

**The mode is the config's.** Each mode is a jump of its own, so a device picks
by config, and can have one of each. For a puck called `mom`:

| Mode | The device gets | Needs | `bin/tpk-ctl mom ...` | Config |
|---|---|---|---|---|
| egress (the default) | the friend's internet: sites see their IP | nothing | `client laptop` (or `--egress`) | `mom.laptop` |
| egress + LAN | the friend's internet and their LAN | `JUMP_LAN="yes"`, then `exit` | `client laptop --egress --lan` | `mom-a.laptop` |
| LAN only | the friend's LAN; its internet stays on the gateway | `JUMP_LANONLY="yes"`, then `exit` | `client laptop --lan` | `mom-l.laptop` |
| the puck's own LAN | the LAN the puck serves as a router (OpenWrt); its internet stays on the gateway | `JUMP_PUCKLAN="yes"`, then `exit` | `client laptop --puck` | `mom-p.laptop` |

The settings go in `~/wg-tunnels/fleet/appliances/<puck>/puck/gateways/<gateway>.conf`; [2.3](#23-optional-access-mode) has
the details, and what "the LAN" is. On the server `dengar`:

```sh
bin/tpk-ctl mom client iphone          # mom.iphone on dengar
bin/tpk-ctl mom client laptop --lan    # with JUMP_LANONLY=yes: mom-l.laptop, the LAN only (2.3)
bin/tpk-ctl mom client laptop --puck   # with JUMP_PUCKLAN=yes: mom-p.laptop, the puck's own LAN
bin/tpk-ctl mom.ig88 client iphone     # when mom serves several gateways: on that one
```

The config lands locally in
`~/wg-tunnels/devices/iphone/config/dengar.mom.iphone.conf`, and the device
keeps its wgt device number (its static address). To show it as a QR code:
`bin/wgt-ctl dengar client show mom.iphone --qr`. On Android, the WireGuard
app takes tunnel names of up to 15 characters, so shorten a longer one
(`dengar.mom.iphone` is 17) when you import it; wgt warns when that applies.

These configs are made with `--warp off`: a `warp.` config would put
Cloudflare WARP inside the jump, and sites would see a Cloudflare IP instead of
the friend's.

**Groups still apply.** A device keeps its static address and its wgt
[groups](../../README.md#groups-who-can-reach-what) whichever config it uses, so
`mom.iphone` reaches the same devices as `iphone`'s other configs. Only its
internet traffic goes through the puck (LAN only: its traffic to the friend's
LAN): traffic to other devices and the server
stays on the gateway, under wgt's group rules. Groups are per server, so set them on
the gateway the puck's jump is on (`bin/wgt-ctl dengar device group iphone home`).

**Check [client], either routing:** with the device's config on, and the
device off your home network (a phone on cellular), `curl https://ifconfig.me`
or the ifconfig.me page shows your home IP: the puck's network, for now, which
`tpk-ctl test` prints as `this network's public IP`. With `wgt`, the
jump comes up only once a device connects through it, so this is its first
test from a real device (`tpk-ctl test`'s end-to-end row tests the same path
from the gateway). A LAN-only config shows the gateway's IP instead, and
reaches the friend's LAN.

## 2.3 [Optional] Access Mode

By default the puck gives clients **egress** only: the friend's internet and
nothing else. With **the LAN** they can also reach devices on the friend's LAN
by IP: a NAS, a printer, the router's page, with the friend's internet or
without it. **Ask the friend first.**

"The LAN" is the subnet the puck is on: at home it's yours, at the friend's it's theirs.
The puck follows when it moves.

It's one way (LAN devices can't reach your clients, and see every connection
as from the puck), by IP only (no AirPlay or network discovery, and names like
`nas.lan` don't resolve), and clients don't get an address on that LAN.

**Per device, with `wgt`** ([2.2](#22-device-configs)'s table): set these in
`~/wg-tunnels/fleet/appliances/<puck>/puck/gateways/<gateway>.conf` and run `bin/tpk-ctl exit`
(`<puck>.<gateway> exit` with several gateways). Each adds a jump, a reverse
tunnel of its own on the puck:

- `JUMP_LAN="yes"`: **egress + LAN**, `wgpka_<gateway>`, for
  `client <device> --egress --lan`. Code: the jump's with `-a` (`mom-a`), or
  `JUMP_LAN_CODE`.
- `JUMP_LANONLY="yes"`: **LAN only**, `wgpkl_<gateway>`, for `client <device> --lan`.
  Code: the jump's with `-l` (`mom-l`), or `JUMP_LANONLY_CODE`. The gateway
  sends only the friend's LAN into it (a wgt routes-only jump,
  `wgt jump add --routes`), so the device's internet leaves from the gateway as
  it would without the puck, and the puck lets it reach nothing but the LAN: a
  remote-access VPN into the friend's home.

Codes are shortened to fit wgt's six characters (`grandma`: `gran-a`, `gran-l`).

**The LAN's addresses through the puck: `10.100.n.x`.** Each link has a fixed
range, `10.100.n.0/24` (n is the link's number, below in [Fixed
values](#fixed-values)), which the puck maps one to one onto the LAN it's on:
the friend's `192.168.1.50` is `10.100.n.50` to your devices. The gateway's
routes are always that range, so they never go stale: when the puck moves
(built at home, dropped off at the friend's, or the friend gets a new router),
the puck remaps it by itself, and nothing on the gateway changes. Two pucks on
LANs with the same addresses (two homes on `192.168.1.0/24`) don't clash
either. `status` and `test` show the mapping (`192.168.1.x as 10.100.0.x`); a
LAN bigger than a /24 is reached for the /24 the puck is in. With egress + LAN,
the LAN's own addresses work too (all of that device's traffic goes to the
puck), and so does `10.100.n.x`. Every range the tools use is in
[NETWORKS.md](../../NETWORKS.md).

**For every client of a gateway:**

```sh
bin/tpk-ctl mode --egress --lan          # the internet and the LAN
bin/tpk-ctl mode --egress                # the internet only (the default)
bin/tpk-ctl mode                         # show it
bin/tpk-ctl mom.ig88 mode --egress --lan # with several gateways: for that one's clients
```

`mode` switches the puck's interface for that gateway, `wgpk_<gateway>` (with `tpk`)
or `wgpke_<gateway>` (with `wgt`); an interface name after the flags picks another
(`bin/tpk-ctl mode --egress wgpka_ig88`). Every client of that
interface gets the same mode, and the other gateways' clients keep theirs.
`--lan` alone is per device only: `mode` refuses it and points to
`JUMP_LANONLY`. The LAN-only jump's `wgpkl_<gateway>` stays LAN only.

Its `10.100.n` map moves with the puck too (above). Through egress + LAN by its
own addresses, it must not overlap the client's own network (see
[Troubleshooting](TROUBLESHOOTING.md)); `10.100.n.x` never does.

**Check [Puck]:** Debian/Pi: `journalctl -u wg-quick@wgpk_<gateway> -n 20` (or `@wgpke_<gateway>`,
`@wgpka_<gateway>`, `@wgpkl_<gateway>`; the ON THE PUCK column of `bin/tpk-ctl gateway` names them);
OpenWrt: `logread -e tunnel-puck-exit` (the exit logs there, tagged `tunnel-puck-exit`). Either shows
`tunnel-puck-exit: ... LAN 192.168.1.50/24 reachable (as 10.100.n.0/24: 192.168.1.x is
10.100.n.x)` (the puck's address on that LAN), with `, no internet` for
`wgpkl_<gateway>`. With `JUMP_LANONLY`, `bin/tpk-ctl test` shows `PASS  the LAN-only
jump <code> sends 10.100.n.0/24 into the puck: its LAN 192.168.1.0/24, 192.168.1.x as
10.100.n.x`. **[client]** on a LAN-only config, ping a LAN device at `10.100.n.<its
last number>`.

### The Puck's Own LAN

(The Tunnel Puck page calls its jump **On router's LAN**.)

Everything above reaches the LAN the puck is *on*: it's a guest on the friend's network,
beside the devices you want. An OpenWrt puck can also be a router (wrt-ctl,
[Appliances](../README.md)) with devices *behind* it, on the LAN it serves (its Wi-Fi,
its LAN port). `JUMP_PUCKLAN="yes"` adds a jump to that LAN: **the puck's own LAN**,
`wgpkp_<gateway>`, coded the jump's with `-p` (`fruit`: `frui-p`), for
`client <device> --puck`. Like the LAN-only jump, the gateway sends only that LAN into it,
and the device's internet leaves from the gateway.

```
your device ──▶ gateway ──▶ puck (router) ── its LAN ──▶ the computer behind it
                            wgpkp_<gateway>     10.20.30.x, reached as 192.168.101.x
```

- **Its addresses:** `10.101.n.0/24`, mapped one to one onto the puck's own LAN, like
  the LAN-only jump's `10.100.n` (the puck's `10.20.30.50` is `10.101.n.50`). Or pick
  them: `JUMP_PUCKLAN_MAP="192.168.101.0/24"` in the gateway file, a private /24 that
  doesn't overlap your devices' own LANs; each puck on a gateway needs its own.
- **One way**, as with the LAN jumps: devices on the puck's LAN can't reach yours, and
  see each connection as from the jump's address (`10.98.n.14`). Give a computer you
  reach this way a fixed address on the puck's LAN (a DHCP reservation).
- **On a puck that's a wrt router too,** the router sends what comes from its LAN into
  its own tunnel: a rule (`ip rule` priority 2590, to `10.98.0.0/16` by the main
  table's own routes) sends the replies back over the jump instead, so the router's
  tunnel and kill switch stay as they are for everything else.
- **The device's internet from where it is (a split tunnel).** A `-p` config, like a
  LAN-only one, sends everything into the gateway (`AllowedIPs = 0.0.0.0/0, ::/0`).
  There, only the puck's LAN goes on to the puck; the rest leaves from the gateway. To
  send only the puck's LAN into the tunnel and keep the device's internet local (quicker
  away from home), list just that LAN and the devices' static addresses (`10.9.0.0/16`
  covers every server's device network; the gateway's own is `10.9.S.0/24`):
  `bin/tpk-ctl client <device> --puck --allowed-ips "192.168.101.0/24, 10.9.0.0/16"`. Use
  your `JUMP_PUCKLAN_MAP`, or the link's `10.101.n.0/24` if you didn't set one.
  - A config that exists already keeps its list (`client` doesn't remake it). Change it
    with `bin/wgt-ctl <gateway> client rotate <code>.<device> --allowed-ips "…"` (new keys,
    delivered as usual).
  - If the device is itself a wrt router (a travel router), then run
    `bin/wrt-ctl <device> sync` on that router, not the puck. Its kill switch is held off
    while a split tunnel is in use
    ([OpenWrt: Split Tunnels](../routers/openwrt/README.md#split-tunnels)).
  - The same works for a LAN-only (`--lan`) config, with the link's `10.100.n.0/24`.

  More: [Split tunnels](../../README.md#split-tunnels).
- **What it changes on the puck:** fw4 forwards tunnel-puck's zone to `lan`
  (`tpk_fwd_lan`); tunnel-puck's own table still lets only this jump past, into that
  LAN alone. A Pi puck has no LAN of its own, and refuses it.

**Check [Puck]:** `logread -e tunnel-puck-exit` shows `wgpkp_<gateway> -> br-lan, LAN
10.20.30.1/24 reachable (as 192.168.101.0/24: 10.20.30.x is 192.168.101.x), no internet`.
`bin/tpk-ctl test` shows `PASS  the puck-LAN jump <code> sends ... into the puck`.
**[client]** on a `-p` config, `ssh` or `ping` a computer behind the puck at its mapped
address.

## 2.4 [Optional] More Pucks, More Gateways

Skip this with one puck and one gateway. Both directions combine: any number of
pucks, each serving any of your gateways.

### One Gateway Serving Several Tunnel Pucks

One gateway can serve several pucks, say one at a friend's and one at your mom's.
Each puck gets its own settings files, and `gateway add` leaves `TPK_LINK` and
`PUCK_PORT` empty in the new one: `link` picks a subnet and port nothing on the
gateway uses, and saves them in that file.

```sh
bin/tpk-ctl new home                    # then fill in ~/wg-tunnels/fleet/appliances/home/puck/puck.conf: SSH_LAN ...
bin/tpk-ctl home config
bin/tpk-ctl home init                   # and so on through the steps, naming the puck each time
bin/tpk-ctl home gateway add dengar
```

Each puck has its own link on the gateway (`wgpk_home`, `wgpk_mom`), with its own
subnet, routing table and rules, so they don't touch each other.
`tpk-ctl config` (and `link` and `exit`, which check first) also refuses a
clash with your other pucks' settings for the same gateway: the same subnet or
port, or (below) the same jump code or client. Two pucks' jumps on one gateway need
different codes, so set `JUMP_CODE` when their names share the first six
characters (`auntie-a` and `auntie-b` both shorten to `auntie`). How clients pick a puck depends on
routing:

- **`TPK_ROUTING=wgt`: each puck is another wgt jump, and a device picks its
  exit by config.** Each puck's jump is its name (`home`, `mom`), unless you
  set `JUMP_CODE`. One phone can have both configs and switch between them:

  ```sh
  bin/tpk-ctl home client phone      # home.phone: out through the friend's
  bin/tpk-ctl mom client phone       # mom.phone: out through your mom's
  ```

  This is plain wgt: it handles any number of jumps, and
  `bin/wgt-ctl WGT_SERVER client list` shows every config and its exit.
- **`TPK_ROUTING=tpk`: each client address belongs to one puck.** List it in
  that puck's `CLIENT_IPS` only. A device that should switch between pucks needs a
  client config per puck on the gateway, each with its own address.

### One Puck, Several Gateways

One puck can also serve several gateways: the clients of each come out at the
friend's. Add them one at a time; each is a gateway settings file of its own, its
own link, and with `wgt` its own reverse tunnel and jump, so adding or removing
one leaves the others alone.

```sh
bin/tpk-ctl mom gateway add dengar   # the first
bin/tpk-ctl mom gateway add ig88     # another: dengar is untouched
bin/tpk-ctl mom gateway              # what it serves
bin/tpk-ctl mom.ig88 client iphone   # a config on ig88 (mom.iphone there)
bin/tpk-ctl mom test                 # the puck, then every gateway
bin/tpk-ctl mom gateway remove ig88  # ig88's configs, jump and link, and fleet/appliances/mom/puck/gateways/ig88.conf
```

```
GATEWAY      ROUTING  STATE    SERVER                   LINK            ON THE PUCK                                     JUMPS
dengar       wgt      serving  dengar                   10.99.0.0/30    wgpk_dengar wgpke_dengar                        mom
ig88         wgt      serving  ig88                     10.99.0.4/30    wgpk_ig88 wgpke_ig88                            mom
```

- **Commands for one gateway** (`link`, `exit`, `client`, `mode`) take it as
  `<puck>.<gateway>`, or ask which when there are several (with no terminal: name
  it, or set `TPK_GATEWAY`). `config`, `status`, `test`, `all`, `disable` and
  `enable` do every gateway, or one if named. The puck's own commands (`init`, `wifi`, `ssh`, `reboot`, `shutdown`,
  `undo`) don't depend on a gateway.
- **A device gets a config on each gateway it should use** (`dengar.mom.iphone`,
  `ig88.mom.iphone`): both come out at the puck, each through its own gateway. Its
  wgt groups and number are per server, as always.
- **Each link gets a subnet free on its gateway and different from the puck's other
  links**, and its interfaces on the puck are named for its gateway (`wgpk_ig88`,
  `wgpke_ig88`). The jump code can be the same on each gateway: codes are per server.
- **The puck is reached through any of its links:** if one gateway is down,
  `tpk-ctl` goes through another's. `gateway remove` doesn't go through the link
  it removes.
- **The puck's bandwidth is shared** between the gateways when several are busy.

---

# Phase 3: Finalize and Validate Connectivity

## 3.1 Harden

- **Storage (Debian/Pi):** power cuts wear out SD cards. Use an SSD (USB boot) if you can.
  The SD-card alternative, raspi-config's overlay file system, also throws away
  every later change, `tpk-ctl` commands and updates included, unless you
  turn it off first. If you use it, turn it on in 4.2, after 4.1.
- **Updates (Debian/Pi):** `init` turned on automatic security updates.
- **tunnel-puck itself:** after pulling a new version of this repo, `tpk-ctl <puck> update` puts
  its scripts on the puck.
- **OpenWrt:** nothing to do here: it runs from flash, procd runs the watchdog, and a new
  release is a reflash ([An OpenWrt Puck](#an-openwrt-puck)).

## 3.2 The Away-from-Home Simulated Test **[Hands]**, then **[Computer]** and **[client]**

Put the puck on a **phone hotspot**: like the friend's network, it's a NAT you don't
control. Any of these works:

- a travel router on the hotspot, with the puck's ethernet plugged into it;
- a USB-to-ethernet adapter tethered to the phone;
- the hotspot's Wi-Fi, on a puck with Wi-Fi. While still on ethernet, run
  `bin/tpk-ctl wifi add "<hotspot>"` ([4.1](#41-network-connectivity-computer)), then
  unplug. After the tests, once ethernet is back in, remove it with
  `bin/tpk-ctl wifi remove "<hotspot>"`. **OpenWrt** (its cable is its LAN until `port
  wan`): `wifi add` the hotspot and turn your home Wi-Fi off (or move away from it);
  afterwards, `wifi remove` the hotspot once it's back on home Wi-Fi.

No reboot is needed: the puck follows the network change on its own.

Keep your computer and the client on another network. "The puck's IP" below
is the hotspot's, which `tpk-ctl test` prints.

| # | Test | Pass |
|---|---|---|
| 1 | **[Computer]** `bin/tpk-ctl test` | `all tests passed`; its `puck: ... via` line says `via the link to <gateway>`. With `wgt`, each gateway's end-to-end row shows the puck's IP |
| 2 | **[client]** (a puck-exit config) `curl https://ifconfig.me` | the puck's IP |
| 3 | **[client]** a DNS leak test (such as dnsleaktest.com) | `tpk`: only the puck's ISP. `wgt`, Pi (or OpenWrt with `dns off`): Cloudflare's resolvers, reached from the puck's IP. OpenWrt with Puck DNS on (the default): the puck's network's resolvers |
| 4 | **[client]** `curl -6 -m 10 https://ifconfig.me` | fails: IPv6 is blocked |
| 5 | **[Computer]** stop the puck's end of one gateway's link. Find its interface in the ON THE PUCK column of `bin/tpk-ctl gateway` (say `wgpk_dengar`), then `bin/tpk-ctl ssh sudo systemctl stop wg-quick@wgpk_dengar` (OpenWrt: `bin/tpk-ctl ssh ifdown wgpk_dengar`) (if `tpk-ctl` came in through that link, the session then hangs: Ctrl-C). Then **[client]**, on a config of that gateway, `curl -m 10 https://ifconfig.me` | times out. It must **not** print the gateway's IP. Other gateways' clients still work |
| 6 | the link still down: **[Computer]** `bin/tpk-ctl test` | its `puck: ... via` line says `via the link to <another gateway>` or `via SSH_CLOUDFLARE`; with neither, it can't reach the puck. That gateway's rows FAIL |
| 7 | **[Computer]** `bin/tpk-ctl ssh sudo systemctl start wg-quick@wgpk_dengar` (OpenWrt: `bin/tpk-ctl ssh ifup wgpk_dengar`) (the interface from test 5; with no other way in: power-cycle the puck) | `tpk-ctl test` passes again |
| 8 | `tpk` only: **[Gateway]** `systemctl stop wg-quick@wgpk_mom` (`wgpk_<puck>`), **[client]** `curl -m 10 https://ifconfig.me`, **[Gateway]** `systemctl start wg-quick@wgpk_mom` | times out (the kill switch). Never the gateway's IP |
| 9 | **[Puck]** `ip route` names the router after `default via`; **[client]** `ping -c2` it | egress only: no reply. Egress + LAN: replies at its own address and at `10.100.n.<last number>`. LAN-only: replies at `10.100.n.<last number>` only (that jump takes only its map) |
| 10 | **[client]** a config that is **not** a puck exit: `curl https://ifconfig.me` | the same IP as before tunnel-puck |

With several gateways, test 2 is worth running on a config of each.

## 3.3 Survive a Power Cut **[Hands]**

Unplug the puck and plug it back in.

**Check [Computer]:** a minute later, untouched, `bin/tpk-ctl test`
passes and test 2 passes again. Drop-off is the same power-up on another
network.

---

# Phase 4: Preparation for Drop-off

## 4.1 Network Connectivity **[Computer]**

By default the puck needs nothing here: plugged into the friend's router by
ethernet, it gets its address by DHCP and works. That's the most reliable, and
the friend sets up nothing.

**Wi-Fi as a fallback (optional):** when no cable is in, the puck joins a saved
Wi-Fi network in range, and it moves between ethernet and Wi-Fi on its own,
ethernet winning when plugged in. It needs the friend's Wi-Fi password, and
helps where a cable can't reach:

```sh
bin/tpk-ctl wifi                              # what's saved, and what the puck is using (reads only)
bin/tpk-ctl wifi add "<friend's network>"     # first in wifi.conf, then pushed (asks for the password; --open: none)
bin/tpk-ctl wifi edit                         # the list, numbered: enable, disable, remove, add; then sync
bin/tpk-ctl wifi remove all                   # back to ethernet only
```

`remove <name>` takes it off the puck and out of `wifi.conf`; `remove all`, the puck only
(`wifi.conf` keeps the list for `wifi sync`). Neither removes the network the puck is
using right now: plug in ethernet first.

**Or keep a list:** several networks, most preferred first,
in `~/wg-tunnels/fleet/appliances/<puck>/wifi.conf`, the box's list, one folder above
`puck/` (wrt-ctl uses the same one)
(`tpk-ctl` keeps it mode 600). One `name::password` per line: an empty
password for an open network, otherwise 8 to 63 characters; a `!` before a line keeps it
on the puck but never joined (`wifi on|off <name>` sets it), and a `captive=off` line turns
Travelmate's portal handling off ([Appliances](../README.md#in-the-store)):

```sh
cp appliances/wifi.conf.example ~/wg-tunnels/fleet/appliances/<puck>/wifi.conf   # or tpk-ctl new made it
bin/tpk-ctl wifi sync                                 # the puck's Wi-Fi becomes this list
```

Among networks in range, the puck joins the highest on the list, and moves on
to the next if one fails to connect. On a Pi, ethernet still wins when plugged in; on an
OpenWrt puck the port comes behind Wi-Fi unless `port priority high`; a link that came
up during a Wi-Fi drop is restarted through Wi-Fi when it's back (the box's
`92-owrt-uplinks` hook, wrt's too).
`sync` removes the networks tunnel-puck saved earlier that aren't on the list
(not the one in use right now) and leaves others alone (on Debian/Pi, one Imager saved;
on OpenWrt, the router's own). Edit the file and sync again to change it; `tpk-ctl all` syncs it
too. With no `wifi.conf`, or one that lists no networks, the puck's Wi-Fi is left as
it is (`wifi sync` refuses an empty list: `wifi remove all` is how to mean that).

On an OpenWrt puck, Travelmate runs this Wi-Fi ([An OpenWrt Puck](#an-openwrt-puck)).

**An OpenWrt puck's port (optional):** only if the puck will plug into the friend's
router by cable. With no free port there, skip this: keep the port as the LAN and use
Wi-Fi alone.

- **One-port router:** its ethernet port is its LAN until you move it. To plug it into
  the friend's router, as a Pi is, make the port the uplink:

  ```sh
  bin/tpk-ctl port priority high   # the cable ahead of Wi-Fi while it's live (default low: Wi-Fi first)
  bin/tpk-ctl port wan      # the port becomes the uplink, by DHCP (asks first)
  ```

  `priority high` is for a puck that lives on the friend's cable, with Wi-Fi as its backup.
  Left at `low`, a puck that also has the friend's Wi-Fi uses the Wi-Fi, and the cable only
  when the Wi-Fi is gone.

  After `port wan`, what's plugged into the port is no longer on the router's LAN,
  so `tpk-ctl` reaches it through the gateway's link: at home, check that
  `bin/tpk-ctl test` passes `via the link to ...` before you unplug.
- **Two-port router:** its wan port is already the uplink for the friend's router, so
  there's nothing to do. `port lan` (below) only if you want it as a second LAN port
  while the uplink is Wi-Fi.

The port's commands, for reference:

```sh
bin/tpk-ctl port          # which it is now
bin/tpk-ctl port lan      # back in the router's LAN (a two-port's wan port: a second LAN port)
bin/tpk-ctl port wan      # the uplink again
bin/tpk-ctl port priority high   # as the uplink, ahead of Wi-Fi (low, the default: behind it)
```

Or in LuCI, System > Startup: `owrt-port`'s **Start** (the uplink) and
**Stop** (the LAN). The port keeps its role across reboots either way.

**Check:** `bin/tpk-ctl test` shows `INFO  uplink: eth0. Saved Wi-Fi: ...`
as you expect.

## 4.2 Drop-off **[Hands]**

**Debian/Pi:** if you use raspi-config's overlay file system ([3.1](#31-harden)), turn it on now.

The friend plugs in ethernet (unless you saved their Wi-Fi) and power. That's
all.

**Check [Computer], within a few minutes:** `bin/tpk-ctl test` passes
and shows the friend's IP, and so does a puck-exit client's
`curl https://ifconfig.me`. Tests 2–4 and 9–10 of [3.2 The Away-from-Home Simulated Test](#32-the-away-from-home-simulated-test-hands-then-computer-and-client) are worth repeating. Run 5–8 there only with the emergency door working, or another gateway's link up: they cut a link, and without another way in only a power cycle brings it back.

If it doesn't come up: ask the friend to check the ethernet lights, then to
unplug the power and plug it back in. Still nothing usually means their
network blocks outbound UDP to `PUCK_PORT`. With the emergency door you'll see it
(`ssh SSH_CLOUDFLARE` works, `test` shows no `wgpk_<gateway>` handshake): set
`PUCK_PORT="443"` in that gateway's settings (if free on the gateway) and run
`bin/tpk-ctl link` (`<puck>.<gateway> link` with several). A puck with
another gateway's link still up is reached through that one instead. With no way
in at all, bring the puck home to change it.

---

# Day to Day

Once a puck is built and dropped off (Phases 1 to 4 above), this is most of what you
run, from the repository's top: `bin/tpk-ctl <puck> …` (the name can go while there's
one puck; `<puck>.<gateway>` for one gateway):

- **How is it?** `status` (reads only): its uplink and LAN, each gateway's link and
  jump, each config with its last handshake and traffic; `status --watch` keeps it on
  screen. `test` says what's wrong, PASS or FAIL.
- **A device through it:** `client <device>` (the friend's IP), `--lan` (the friend's
  LAN only), `--egress --lan` (both). The friend's LAN is reached as `10.100.n.x`
  ([2.3](#23-optional-access-mode)). An OpenWrt puck that's also a router: `--puck`,
  the LAN it serves itself ([The Puck's Own LAN](#the-pucks-own-lan)).
- **Off and on, nothing deleted:** `disable [<device>]`, `enable [<device>]`
  ([Turning Clients Off and On](#turning-clients-off-and-on)).
- **Its Wi-Fi:** `wifi edit` (a numbered list, then sync), or edit `wifi.conf` (and on
  OpenWrt `ap.conf`, what it broadcasts), then `wifi sync` or `ap sync`; `wifi add <name>`
  (first in `wifi.conf`, then pushed; `--open` for no password)
  ([Appliances](../README.md#in-the-store)).
- **A shell on it:** `ssh`, the first way that answers (its LAN, a gateway's link, or
  Cloudflare).
- **A gateway was restored, moved, or changed IP:** `link`, then `test` ([Details](#details)). `wgt-ctl <server> move` names the pucks to re-link, and ends with each one's line ([the checklist](../../README.md#moving-or-rebuilding-a-server)).
- **What's on it:** `check` (reads only: what's there and what would clash); then
  [Troubleshooting](TROUBLESHOOTING.md).

## Details

- **Add or remove a `tpk` client:** edit `CLIENT_IPS` (and `CLIENT_IP6S`) in
  that gateway's settings file, then `bin/tpk-ctl link`. A removed client's
  rules are removed too.
- **Add a `wgt` device:** `bin/tpk-ctl client <device>` (`<puck>.<gateway> client` with several gateways; [2.2](#22-device-configs)).
- **Serve another gateway, or stop serving one:** `gateway add <gateway>`, `gateway remove <gateway>`
  ([One puck, several gateways](#one-puck-several-gateways)).
- **After `wgt restore` or `wgt-ctl move` on the gateway:** wgt's backups include
  `wgpk_<puck>`, but restoring doesn't bring the link back up: run
  `bin/tpk-ctl <puck>.<gateway> link`.
- **Your gateway's IP changes:** the puck looks up `GATEWAY_HOST` (with `wgt`, the
  server's address in `bin/wgt-ctl list`) only when the link starts. If it's
  an IP rather than a name, update it there and run
  `bin/tpk-ctl <puck>.<gateway> link`. With a name, once DNS has the new IP: `bin/tpk-ctl ssh sudo systemctl restart wg-quick@wgpk_<gateway>` (OpenWrt: `bin/tpk-ctl ssh ifup wgpk_<gateway>`, which restarts it) (it
  goes through another gateway's link or Cloudflare, since this link is down), or
  have the friend power-cycle the puck.
- **Look around on the puck:** `bin/tpk-ctl ssh`, the first way that
  answers.
- **At a glance:** `bin/tpk-ctl status`, read-only and quick. It shows:
  - how the puck was reached, its uplink and LAN, its public IP and Wi-Fi;
  - per gateway: its state (`serving`, `partly`, `disabled`, or `link off`/`clients off`
    when switched off on the puck's page), the link's and the rtun's last handshakes,
    and the jump's state;
  - under each gateway, each config on the jump with its last handshake and traffic (RX
    and TX as the gateway counts them, the same columns as `wgt client list`), or
    `disabled`. With `tpk`, each of `CLIENT_IPS`, from the gateway's WireGuard.

  `test` says why something's off. `status --watch [seconds]` keeps it on screen, redrawn
  every 5s (each round takes a few seconds of ssh), until Ctrl-C. `status --alert` is the
  same, plus an alert when a config connects (its last handshake goes under 3 minutes
  after it wasn't): a desktop notification with a sound (macOS, or `notify-send` on
  Linux), the terminal's bell, and a line saying which. It's silent otherwise. On a wgt
  gateway, `bin/wgt-ctl <gateway> client list --watch` (or `--alert`) is the gateway's
  whole table, live.

  ```
  mom: via the link to dengar, through root@dengar.example.com
    uplink eth0 (LAN 192.168.1.0/24), public IP 203.0.113.7, saved Wi-Fi: none
  Puck DNS: off: devices use their own DNS (an OpenWrt puck: tpk-ctl dns on)
  GATEWAY    STATE      LINK                     RTUN                      JUMP
  dengar     partly     wgpk_dengar 19s ago      wgpke_dengar 8m ago       mom idle
    CONFIG                       LAST HANDSHAKE RX      TX
    mom.iphone                   3h ago         2.2M    12M
    mom.laptop                   disabled       0       0

  ig88       serving    wgpk_ig88 78s ago        wgpke_ig88 5m ago         mom up, no WARP (1 active)
    CONFIG                       LAST HANDSHAKE RX      TX
    mom.iphone                   1m ago         330K    75K
  ```

## Turning Clients Off and On

Without deleting anything: keys, configs and addresses stay, and the puck, its
links and rtuns stay up (`test` still passes). A device that's off gets no
connection; one let back in works with the config it has, no new QR code.

| Turn off | Back on | What |
|---|---|---|
| `bin/tpk-ctl mom disable iphone` | `bin/tpk-ctl mom enable iphone` | one device's configs through the puck, on every gateway (or `mom.ig88 ...`: one); `wgt` gateways only |
| `bin/tpk-ctl mom disable` | `bin/tpk-ctl mom enable` | every client of the puck, on every gateway (or one) |
| `bin/wgt-ctl ig88 client disable mom.iphone` | `... client enable mom.iphone` | one config on a gateway, puck or not (wgt itself) |
| `bin/wgt-ctl ig88 client disable --all` | `... client enable --all` | every config on a gateway, puck or not (wgt itself) |

With `wgt` they all run `wgt client disable` / `enable`. `enable` lets back in
only what its own `disable` turned off: `tpk-ctl` keeps those configs' names in
the gateway's settings file (`TPK_DISABLED_CONFIGS`), and wgt keeps `--all`'s in
`clients.disabled-all`, so a config you turned off yourself stays off. A config
made while the puck is disabled works at once (`disable` again turns it off
too). `status` and `gateway` show a gateway as `disabled` (`TPK_DISABLED="yes"` in its
settings file), or `partly` with only some devices off.

On an OpenWrt puck, its Tunnel Puck page has a second, puck-side switch per gateway:
**Disable clients** (its jumps down, the link up) or **Disable link** (both down), kept
through reboots ([The Tunnel Puck Page](#the-tunnel-puck-page-openwrt)). `tpk-ctl disable` and `enable`
don't change it, nor it them; `status` then shows that gateway as `link off` or
`clients off` (`gateway` still shows the gateway's side).

With `tpk`, `disable` is for the whole gateway only (`link` is rebuilt without
`CLIENT_IPS`'s routing, so the kill switch blocks them: no internet, never the
gateway's IP). For one device, take its address out of `CLIENT_IPS` and run
`link`.

## The Tunnel Puck Page (OpenWrt)

LuCI, Services > **Tunnel Puck**, shows:

- **The puck:** whether it's on and starts at boot, the ethernet port's role, the uplink
  and the DHCP server that gave it its address (the network's router, or the box this one is
  cabled into, named when it's one of yours over pucknet), the Wi-Fi uplink as Travelmate
  reports it (the network it's on and its status; `net cp` is a captive portal), and
  [pucknet](../pucknet/README.md#checking-it): the boxes it's linked with, by name, and which way.
- **One section per gateway:** **The link**, this router's own connection to that gateway
  (last handshake; traffic received and sent; how long it's been up; its address). Under
  it is each jump, named for what that gateway's devices get through it:
  - **Using router's internet**: egress, `wgpke_`
  - **Using router's internet + uplink's LAN**: egress + LAN, `wgpka_`
  - **On uplink's LAN**: LAN only, `wgpkl_`
  - **On router's LAN**: the puck's own LAN, `wgpkp_`, with the LAN it reaches
    (`10.20.30.x here, 192.168.101.x to them`)

  The name follows the jump's mode: after `tpk-ctl mode --egress --lan`, the `wgpke_` jump
  reads "… + uplink's LAN". A jump with no handshake since it came up says **idle: no
  device using it**.

Each switch sits on the line it changes:

- **The Tunnel Puck line:** on and off, and at boot.
- **The Puck DNS line:** **On** (the default): devices use the tunnel puck's DNS. **Off**: devices use their own DNS, which some networks block. The same as `tpk-ctl dns on|off` ([Commands](#commands)).
- **The Ethernet port line:** the port's role. It asks first when the move can cut you
  off: a one-port router's port becoming the uplink (your browser may be on that cable),
  or a two-port router's wan port becoming a LAN port.
- **Each gateway's state line:** two buttons.
  - **Disable clients:** its jumps go down and the link stays up. Its devices get no
    exit, since the gateway fails closed, and the router is still reached through the
    link. Not offered for a `TPK_ROUTING="tpk"` gateway, whose clients exit through the
    link itself.
  - **Disable link:** the link and its jumps go down. It asks first, as your browser may
    be on that link. Away from home, with no other gateway's link: it leaves no way in
    (an OpenWrt puck has no emergency door), and a power cycle doesn't undo it; only
    someone on the puck's own LAN or Wi-Fi can turn it back on. The same goes for
    Stopping `tunnel-puck` and disabling it at boot (System > Startup).

Either stays off through reboots, and through `tpk-ctl link`, `exit` and `mode`, until its
**Enable link** or **Enable clients** button (or `tunnel-puck-gateway <gateway> on` on the
router). This is the puck's side only: `tpk-ctl <puck>.<gateway> disable` turns the clients
off on the gateway instead ([Turning Clients Off and On](#turning-clients-off-and-on)).
`tpk-ctl status` shows such a gateway as **link off** or **clients off**, and `test` skips
what's switched off.

After the first `link`, or a `link` that brings new buttons, log out of LuCI and back in
to see the page (a session keeps the permissions it logged in with).

The whole-puck switches are also in System > Startup: `tunnel-puck` (Start and Stop its
links and jumps; Enable and Disable them at boot) and `owrt-port` (the box's, wrt's too:
Start makes the ethernet port the uplink, Stop puts it back in the LAN).

# Undo **[Computer]**

```sh
bin/tpk-ctl gateway remove dengar  # one gateway: its configs, jumps and link, and its settings file
bin/tpk-ctl undo                   # every gateway's tunnel-puck parts, then the puck's WireGuard parts
bin/tpk-ctl undo all               # the same, plus cloudflared on the puck
```

With `wgt`, taking a gateway away also removes **the device configs that use the
puck's jumps there** (`<code>.<device>`, the ones `client` made), since
without the jump they lead nowhere. It names them and asks before it
changes anything (`undo`: once for each gateway). They're gone for good: making one again issues new keys, so
the device needs its new config (or QR code). wgt-ctl keeps your old copy in
`~/wg-tunnels` as a `.bak`, but the gateway no longer accepts its key. If you
only need new rtun keys, or are replacing the puck, don't remove the gateway:
`TPK_RENEW=1 bin/tpk-ctl <puck>.<gateway> exit` makes new rtun keys (and puts
`wgpke_<gateway>` back to egress: run `mode --egress --lan` again if you had set it), and for
a reflashed puck you run `link`, then `exit`. Neither touches device configs.

None of these goes through a link it removes: they reach the puck through
another gateway's link, `SSH_LAN` or `SSH_CLOUDFLARE`. Away from home, `undo` needs the
emergency door: through links alone it stops before the last one (nothing changed there). `undo` keeps the settings files, so `gateway add` (or `all`)
builds it again. After `undo all`, delete the tunnel and the Access application
in the dashboard **[Browser]**.

**Check [Gateway], on each gateway taken away:** `ip rule` shows none of this puck's
rules ([Fixed values](#fixed-values)), `wgt jump list` no longer shows the code(s), and clients
are back on their usual routes. `bin/tpk-ctl gateway` no longer lists a
removed gateway.

# Troubleshooting

In [TROUBLESHOOTING.md](TROUBLESHOOTING.md): each symptom, and where to look.

---

# Reference

## Commands

**A menu:** run `bin/tpk-ctl` with no arguments at a terminal (or `tpk-ctl menu`, which
needs a terminal). Pick the puck (with several; `p` at the topics changes it), then a topic,
then what to do, each a short numbered list on a clean screen (`b` goes back, `q` quits); a
gateway is picked from the puck's (with one, it's taken, except to remove one), and what a device's config reaches is a plain choice instead of
`--egress`/`--lan`/`--puck`. Each choice shows the command it stands for.

All from **[Computer]**, as `bin/tpk-ctl [<puck>[.<gateway>]] <command>`
(`<puck>` can be left out with one puck, `.<gateway>` with one gateway; with several it
asks):

| Command | Does |
|---|---|
| `new [<name>] [--wifi]` | a new puck's settings file from the template (asks the name), and with `--wifi` or a yes its Wi-Fi list |
| `config` | prints the settings, the puck's and each gateway's, and checks them |
| `ssh-config` | the `~/.ssh/config` entry for `SSH_CLOUDFLARE`, printed |
| `ssh-config install` | every puck's entry into your ssh config (its own file, plus one `Include` line); not needed by `tpk-ctl` itself |
| `check` | reads only, on the puck: what's there (OS, packages, flash, the LAN, Wi-Fi, the port) and anything that would clash with tunnel-puck (PASS, INFO, WARN, CLASH; fails on a CLASH); then notes what it found in the box's `README.md` block |
| `init` | the puck: package updates, automatic security updates, the hardware watchdog, and with the door, cloudflared (OpenWrt: its hostname set to its folder's name, as stored (`fleet/appliances/<puck>`, not `PUCK_NAME`), each time; with no uplink yet, `wifi.conf`'s first network joined; WireGuard, Travelmate and curl, then the network restarts once if netifd hasn't WireGuard yet) |
| `update` | the puck: tunnel-puck's own scripts, service, hooks and web page as this checkout has them, whether or not it has a gateway (`link`, `exit` and `all` place them too, for a gateway); on OpenWrt the Wi-Fi helper where `wifi sync` put it, and pucknet where the puck has it. No packages, links, keys or settings change. A running link isn't restarted: `all` redoes the links |
| `port [wan\|lan]` | the ethernet ports: which they are; on OpenWrt, one port: the uplink or the LAN (`wan` asks first); two ports: the wan port the uplink or a second LAN port ([4.1](#41-network-connectivity-computer)) |
| `port priority [high\|low]` | OpenWrt, one port: as the uplink, behind Wi-Fi (`low`, the default: a backup, and the way to chain boxes with [pucknet](../pucknet/README.md)) or ahead of it while its cable is live (`high`). The box's, the same as wrt-ctl's ([its README](../routers/openwrt/README.md)) |
| `gateway add <gateway>` | serve a gateway: its settings file if missing (`wgt`, ready, for a server in `bin/wgt-ctl list`; else `tpk`, to fill in), then `link`, `exit` and `test` for it |
| `gateway [list]` | the gateways the puck serves, from their settings files: routing, state (`serving`, `partly`, `disabled`, or `-` before `link`), server, link subnet, the puck's interfaces, jumps (`status` checks them live) |
| `gateway remove <gateway>` | with `wgt`, the device configs on the puck's jumps there and the jumps; its link on both ends; then its settings file (asks first) |
| `link` | one gateway. The gateway picks a free subnet (apart from the puck's other links) and port the first time. The puck: WireGuard, IP forwarding, a retry at boot, its key, and a hook that moves the exit rules when the network changes. The gateway: its key, its end of the link (`wgpk_<puck>`), `PUCK_PORT/udp` in ufw if active, and with `tpk` the routing and kill switch for `CLIENT_IPS`. Then the puck's end (`wgpk_<gateway>`) |
| `exit` | one gateway. `tpk`: the DNS resolver (unbound) on the puck. `wgt`: the reverse tunnel(s) on the puck (`wgpke_<gateway>`, and `wgpka_<gateway>`, `wgpkl_<gateway>`, `wgpkp_<gateway>` when on), piped into `wgt jump add` on the gateway; the LAN-only jump's routes set to the link's `10.100.n.0/24`, the puck-LAN jump's to its map; a jump already there is relabelled to `JUMP_*_LABEL (puck)` if it differs (it asks first) |
| `all` | `link` and `exit` for each gateway (or the one named), then `wifi sync` (only with a `wifi.conf` that lists networks), `test` |
| `client <device> ([--egress] [--lan] \| --puck) [--allowed-ips <cidrs>]` | `wgt`, one gateway: a config for the device: the internet (no flags, `--egress`), the internet and the LAN (`--egress --lan`: `JUMP_LAN`), the LAN only (`--lan`: `JUMP_LANONLY`), or the puck's own LAN only (`--puck`: `JUMP_PUCKLAN`) ([2.2](#22-device-configs)). `--allowed-ips`: only those networks into the tunnel, the rest from where the device is ([split tunnel](#the-pucks-own-lan)); a config that exists already keeps its own (`wgt-ctl <gateway> client rotate … --allowed-ips`) |
| `mode [--egress [--lan]] [<interface>]` | one gateway, every client: the internet only, or the friend's LAN too (default `wgpk_<gateway>` or `wgpke_<gateway>`); no flags: show it. `--lan` alone is per device (`client --lan`) |
| `disable [<device>]`, `enable [<device>]` | the puck's clients (or one device's) off and back on, on every gateway or the one named; nothing deleted ([Turning clients off and on](#turning-clients-off-and-on)) |
| `status [--watch\|--alert [<seconds>]]` | at a glance, read-only: the puck, then per gateway (or the one named) its state, handshakes, jump and configs; `--watch`: redrawn every 5 seconds (or `<seconds>`), `--alert`: the same with a bell when a client connects |
| `wifi`, `wifi add <name> [--open]`, `wifi remove <name>\|all`, `wifi on\|off <name>` | the puck's saved Wi-Fi, one network at a time (`wifi` reads only). `add` puts it first in `wifi.conf` (asks for the password, `--open` for none), then syncs; `on`/`off` take away or add the `!` before its line, then sync; `remove <name>`: off the puck and out of `wifi.conf`, `remove all`: the puck only (the list stays for `wifi sync`); `remove` refuses the uplink, `all` too |
| `wifi edit` | `wifi.conf`'s networks, numbered, beside what the puck has now and what a sync does there (one only the puck has is removed, unless kept): enable, disable, remove, a new password, use the puck's, add, start over from the puck's list; then sync (saves `wifi.conf` and makes the puck exactly that list, but the network it's on right now stays until it's off it, and on a Pi, networks saved outside tunnel-puck, like Imager's, are neither shown nor touched; asks first, `TPK_YES` doesn't answer it) or quit. It needs a terminal |
| `wifi sync` | the puck's saved Wi-Fi becomes `fleet/appliances/<puck>/wifi.conf`, in its order (an empty list is refused) |
| `ap [list]`, `ap sync`, `ap use <name>` | OpenWrt: the Wi-Fi the puck broadcasts, from `fleet/appliances/<puck>/ap.conf` (the first is on; see [Appliances](../README.md)) |
| `dns [on\|off]` | OpenWrt: **Puck DNS**, for devices using the puck's internet (egress and egress + LAN jumps). **on** (the default): the puck answers their DNS itself (its resolver, dnsmasq, from the network's DNS), so they work on a network that blocks outside DNS (hotels, some guest Wi-Fi); the network then sees which names are looked up, as it would for any device there. **off**: their DNS goes out as the device asked (its config's `DNS`, 1.1.1.1). Kept through reboots; the jumps that are up move at once. LAN-only jumps get the gateway's internet, and DNS, either way. A Pi puck: always off. No argument shows which |
| `https [on\|off]` | OpenWrt: LuCI's page over HTTPS (on: plain HTTP is sent there) or plain HTTP only (off: nothing on 443). A small router does TLS in software, 0.3–1 s a connection, so off is much quicker. One of the router's own settings (`uhttpd.main`) tunnel-puck changes only when asked (`lan` is the other; `init` also sets the hostname, each time); no argument shows which it is |
| `lan [<address>/<bits>]` | OpenWrt: the box's LAN address (`network.lan.ipaddr`), like `192.168.100.1/24`; no argument: what it is. Asks first: a session over the LAN ends, and the LAN's devices need a new address (unplug and replug, or renew the lease). Refused when it overlaps the uplink's network, the tools' ranges ([NETWORKS.md](../../NETWORKS.md)) or a puck's own-LAN map (`JUMP_PUCKLAN_MAP`). The box's settings that reach it at the old address follow (`puck.conf`'s `SSH_LAN`, and `router.conf`'s `SSH` on a box that's a wrt router too); one naming it by hostname is left. So does ssh's key for it (`~/.ssh/known_hosts`: the key known at the old address, known at the new one too; a different key already there is left, with a warning). wrt-ctl's `lan` is the same |
| `pucknet [join\|host on\|off \| revoke \| psk new \| secret new]` | [pucknet](../pucknet/README.md), the link between your boxes when one is cabled into another: set it up or bring it up to date (`all` runs it); the box's switches (join through its uplink, host boxes on its LAN); retire a lost box's slot; a new fleet PresharedKey or secret. wrt-ctl's `pucknet` is the same |
| `test` | PASS/FAIL: the puck, then each gateway (or the one named) on both ends; with `wgt`, the LAN-only jump's routes (the link's `10.100.n.0/24`), then a client's way out end to end (`wgt jump test`: the IP must be the puck's) |
| `ssh [<command>]` | a shell (or one command) on the puck, the first way that answers |
| `reboot` | restart the puck, and wait until it answers again |
| `shutdown` | power the puck off cleanly, safe to unplug (asks first: away from home, someone must replug it) |
| `undo [all]` | take it off every gateway, device configs included, as `gateway remove` does, and the puck (`all`: cloudflared too); the settings files, and on OpenWrt the box's Wi-Fi, its hostname and its port as it's set (`port lan` puts it back), stay |

Environment variables:

| Variable | Does |
|---|---|
| `TPK_DRY_RUN=1` | shows what would run, and changes nothing |
| `TPK_YES=1` | answers yes to what it asks before a change (the gateway's "This changes the gateway ... Continue?", `shutdown`, `port wan`, `lan`, the Wi-Fi takeover), except `wifi edit`'s; `new`'s questions and the short-name prompt are still asked at a terminal |
| `WGT_NO_MENU=1` | `tpk-ctl` with no arguments prints the help instead of opening the menu |
| `TPK_RENEW=1` | with `exit`: makes new jump keys |
| `TPK_TAKEOVER=1` | with `exit`: lets this puck take over a jump code the gateway already uses for something else (normally refused, since `wgt jump add` would repoint it and `undo` would delete it) |
| `TPK_PUCK=<name>` | the puck to offer as the default when it asks; with no terminal to ask on, the puck it uses |
| `TPK_GATEWAY=<gateway>` | the same for which gateway, for a command about one gateway |

## How tpk-ctl Reaches the Machines

**The puck:** every command, and `bin/tpk-ctl <puck> ssh` for a shell
(or `ssh <command>` for one command), takes the first way that answers, and
says which:

1. `SSH_LAN`, on your home network.
2. Through each gateway over its link in turn (`ssh -J GATEWAY_SSH <user>@<the puck's link address>`).
3. [pucknet](../pucknet/README.md), `<user>@10.102.0.<slot>`, when this computer is on a box
   the puck is cabled to (its host key kept as `pucknet-<puck>`).
4. `SSH_CLOUDFLARE`, the emergency door.

**The gateway:** with `tpk`, `GATEWAY_SSH` over plain ssh. With `wgt`, through
`wgt-ctl`: its server list and host-key checks, and every wgt command as
`wgt-ctl WGT_SERVER ...`, so configs reach `~/wg-tunnels`. Run `bin/tpk-ctl` from
its checkout (an alias to it, not a symlink): it uses that checkout's `bin/wgt-ctl`
and `appliances/tunnel-puck/scripts/` (on OpenWrt, also
`appliances/routers/openwrt/scripts/openwrt-lib.sh`).

**The scripts:**

| Script | Runs |
|---|---|
| `bin/tpk-ctl` | on your computer: the management script, the one you run |
| `scripts/puck.sh` | on the puck, as root, sent by `tpk-ctl` after `ids.sh`, `puck-lib.sh` and the puck's own `puck-debian.sh` or `puck-openwrt.sh` (the top says how to run it by hand) |
| `bin/wgt gateway <step>` | on the gateway, as root, from its own wireguard-tools checkout (a wgt server's login line names it; else `/opt/wireguard-tools`): `tpk-ctl` sends only the settings, on stdin. Every gateway's checkout needs a recent pull |
| `scripts/tunnel-puck-exit` | installed on the puck: the exit's firewall rules (`exit-debian.sh` or `exit-openwrt.sh` put in) |
| `../routers/openwrt/scripts/owrt-port` | installed on an OpenWrt puck (and by wrt-ctl): the box's ethernet (one port: LAN or uplink; two: the wan port the uplink or a LAN port), an uplink network into the wan zone, and tunnels back onto the best uplink (`endpoints`) |
| `scripts/tunnel-puck-gateway` | installed on an OpenWrt puck: one gateway's link or clients off and on (the page's buttons; kept through reboots) |
| `scripts/luci/` | installed on an OpenWrt puck with LuCI: the Tunnel Puck page |

**The puck's host key**, when reached through the link, is kept under its name
(`tunnel-puck-<puck>`) in `~/.config/tunnel-puck/known_hosts`, not under its
link address: link addresses are reused, by a reflashed puck or a new puck on
an old one's subnet. `link` forgets it each time it builds the link, and the
next connection learns it again; the link itself is authenticated by
WireGuard's keys. That first connection takes whatever key answers
(`StrictHostKeyChecking=accept-new`): it's trusted because only the puck holding the
link's WireGuard key can answer at that address, not by checking the key itself. After
that, a changed key stops ssh (a reflashed puck: run `link`, which forgets the old one).
The folder is kept 0700 and the file 0600.

**Secrets** never go on a command line. The token and the Wi-Fi password
travel inside ssh into root-only files, and the jump file goes from the puck to
the gateway through a pipe.

## What the Scripts Change

**On a Debian/Pi puck:**

| File or setting | Routing | Made by | What it is |
|---|---|---|---|
| `/etc/wireguard/wgpk_<gateway>.*` | `tpk` or `wgt` | `link` | the link to one gateway: config and keys (with `tpk`, also the exit rules) |
| `/usr/local/sbin/tunnel-puck-exit` | `tpk` or `wgt` | `link` | the exit's firewall rules |
| `/etc/sysctl.d/99-tunnel-puck.conf` | `tpk` or `wgt` | `link` | IP forwarding on |
| `/etc/systemd/system/wg-quick@.service.d/tunnel-puck-retry.conf` | `tpk` or `wgt` | `link` | `wg-quick` keeps retrying at boot |
| `/etc/NetworkManager/dispatcher.d/90-tunnel-puck` | `tpk` or `wgt` | `link` | moves the exit rules when the network changes |
| `/etc/unbound/unbound.conf.d/tunnel-puck.conf`, `tunnel-puck-<n>.conf` | `tpk` | `exit` | the DNS resolver for puck-exit clients, and each link's address for it |
| `/etc/wireguard/pucknet.conf`, `/etc/pucknet/`, `/usr/local/sbin/pucknet`, `/etc/NetworkManager/dispatcher.d/91-pucknet`, `pucknet-watch.service` | either | `pucknet`, `all` | [pucknet](../pucknet/README.md), the link between the boxes: this puck's address only (a Pi has no LAN of its own), nothing forwarded |
| `/etc/wireguard/wgpke_<gateway>.*`, `wgpka_<gateway>.*`, `wgpkl_<gateway>.*` | `wgt` | `exit` | the reverse tunnel(s) one gateway reaches in through (wgt's jump): config, keys and exit rules |
| `/etc/wireguard/jump-for-gateway<n>*.conf` | `wgt` | `exit`, briefly | the jump file for the gateway, deleted once wgt has it |
| `RuntimeWatchdogSec=15` in `/etc/systemd/system.conf` | `tpk` or `wgt` | `init` | the hardware watchdog |
| `unattended-upgrades` | `tpk` or `wgt` | `init` | automatic security updates |
| Cloudflare's apt repository, `/etc/systemd/system/tunnel-puck-cloudflared.service` (when a Cloudflare Tunnel is configured, [1.2b](#12b-optional-the-emergency-door-cloudflare-browser)) | `tpk` or `wgt` | `init` | cloudflared and its service |
| `/etc/cloudflared/tunnel-puck.env` (when a Cloudflare Tunnel is configured, [1.2b](#12b-optional-the-emergency-door-cloudflare-browser)) | `tpk` or `wgt` | `init` | the tunnel token (mode 600) |
| `/etc/NetworkManager/system-connections/tunnel-puck-*.nmconnection` | `tpk` or `wgt` | `wifi add`, `wifi sync` | a saved Wi-Fi network, with its password (mode 600) |

**On an OpenWrt puck,** instead of the systemd, NetworkManager and apt rows above
(the `/etc/wireguard` files and `tunnel-puck-exit` are the same):

| File or setting | Made by | What it is |
|---|---|---|
| uci `network.wgpk_<gateway>`, `wgpke_<gateway>` ... and `<interface>_peer` | `link`, `exit` | each interface, from its `/etc/wireguard/<interface>.conf` |
| uci `firewall.tpk_zone`, `tpk_fwd_wan` | `link` | the links' and jumps' zone, and its way to wan (where every uplink is) |
| an entry in the wan zone's networks | `wifi`, `port wan` | each uplink network it makes (the box's Wi-Fi `owrt_wwan`, its port's `owrt_wan`), in the router's wan zone as Travelmate puts its own; taken out with it |
| `/etc/init.d/tunnel-puck`, `/etc/init.d/owrt-port` | `link` | LuCI's System > Startup switches: the links and jumps on or off (they start through it: `auto 0`), and the port's role |
| `/usr/local/sbin/owrt-port`, `/etc/hotplug.d/iface/92-owrt-uplinks` | `link` (wrt-ctl's `sync` too) | the box's: moves the port, puts an uplink network in the router's wan zone, and (the hook) restarts a link or tunnel left on a worse uplink when the better one, or that tunnel, comes up; `undo` leaves them while the port is moved, or wrt is there |
| nftables table `inet tunnel_puck` | `link`, `exit` | the exit's rules (fw4's own table is left alone) |
| `/etc/hotplug.d/iface/90-tunnel-puck` | `link` | runs each exit as its interface comes and goes, follows the uplink, restarts a link that couldn't start |
| pucknet: uci `network.pucknet*`, `firewall.pn_*`, `/etc/pucknet/`, `/usr/local/sbin/pucknet`, `/etc/init.d/pucknet` (the minute check), its hook and fw4 includes | `pucknet`, `all` (wrt-ctl's `sync` too) | the link between the boxes, the box's: [its README](../pucknet/README.md#on-the-box) lists each; `undo` leaves it while wrt is on the box |
| `/etc/tunnel-puck/dns` | `dns`; the page's button | Puck DNS: `off`, the jumps' devices' DNS goes out as asked; none (or `on`), the puck answers it (a port 53 redirect in each internet jump's rules, `d_<interface>` in `inet tunnel_puck`). `undo` takes it away |
| `/usr/local/sbin/tunnel-puck-gateway`, `/etc/tunnel-puck/off/<gateway>` | `link`, `exit`; the page's buttons | one gateway's link, or only its clients (its jumps), switched off and kept off through reboots; the service, the hotplug hook, `link`, `exit` and `mode` leave those down. `gateway remove` drops its file, `undo` all of it |
| uci `travelmate.owrt_up_*`, `wireless.owrt_sta_*` (the box's: wrt writes the same) | `wifi add`, `wifi sync`, `init` (with no uplink yet) | Travelmate's list of uplinks, and a station for a network the router has none for (with its password) |
| `/usr/local/sbin/owrt-wifi`, its line in `/etc/crontabs/root`, `/lib/upgrade/keep.d/owrt-wifi` | `wifi add`, `wifi sync` | every 10 minutes, switches a network the list has on back on when Travelmate gave up on it (3 failed joins); `wifi remove all` takes them away |
| uci `network.owrt_wwan` | `wifi add`, `wifi sync` | Travelmate's uplink network, only on a router without one of its own (`wifi remove all` takes it away) |
| `/etc/owrt/stations-was`, `/etc/owrt/uplinks-was` | `wifi add`, `wifi sync` | how the router's own stations and Travelmate entries were, for `wifi remove all` (a `wifi edit` sync deletes them, with those entries) |
| uci `network.owrt_wan`, `/etc/owrt/port-lan` | `port wan` | a one-port router: the port as the uplink (behind Wi-Fi; ahead at priority high), and the port it took from the LAN bridge |
| `/etc/owrt/port-priority` | `port priority high` | the port's priority as an uplink: there, `high`; gone, `low` |
| `wan`/`wan6` off, the wan port in `br-lan`, `/etc/owrt/wan-port` | `port lan` | a two-port router: its wan port as a LAN port, and how wan and wan6 were |
| uci `network.lan.ipaddr` (`netmask` dropped) | `lan <address>/<bits>` | the box's LAN address, only when asked; `undo` leaves it |
| uci `system.@system[0].hostname` | `init` | the box's hostname: its folder's name (`fleet/appliances/<puck>`, not `PUCK_NAME`), each time; `undo` leaves it |
| `/lib/upgrade/keep.d/tunnel-puck`, `/lib/upgrade/keep.d/owrt` (the port helper's) | `link` | its files (the links' keys in `/etc/wireguard` among them), listed so the router's backups (`sysupgrade -b`, LuCI's Backup) and a reflash that keeps settings carry them (`/etc/config` is kept anyway); `undo` takes them away |
| LuCI's Tunnel Puck page: `/usr/local/sbin/tunnel-puck-status`, `/www/luci-static/resources/view/tunnel-puck.js`, `/usr/share/luci/menu.d/luci-app-tunnel-puck.json`, `/usr/share/rpcd/acl.d/luci-app-tunnel-puck.json` | `link`, `exit` | where LuCI is installed |

**On the gateway:**

| File or setting | Routing | Made by | What it is |
|---|---|---|---|
| `/etc/wireguard/wgpk_<puck>.*` | `tpk` or `wgt` | `link` | the link to the puck: config and keys. With `tpk`, it also routes `CLIENT_IPS` to the puck and redirects their DNS |
| a ufw rule for `PUCK_PORT/udp` | `tpk` or `wgt` | `link`, if ufw is active | lets the puck dial in |
| `/usr/local/sbin/tunnel-puck-killswitch-<puck>`, `/etc/systemd/system/tunnel-puck-killswitch-<puck>.service` | `tpk` | `link` | the kill switch (with `wgt`, wgt's own fail-closed does this) |
| wgt's jumps and client configs | `wgt` | `exit`, `client` | made by wgt itself (`wgt jump add`, `wgt client add`) |

tunnel-puck never edits `WG_IF`'s configuration or wgt's files itself. With
`wgt`, every change on the gateway goes through `wgt-ctl`: the jumps `exit` adds,
the configs `client` makes, `disable`/`enable`, and their removal by
`gateway remove` and `undo`.

## Fixed Values

Interface names come from the machine at the other end: the puck's name on the
gateway, the gateway's name on the puck. Everything else comes from the
link's subnet, `TPK_LINK`: the n-th /30 in `10.99.0.0/24` (n from 0 to 63),
which `link` picks from what's free on the gateway and among the puck's other
links. They're chosen to avoid wgt's numbers (tables `100`, `200`–`250`, rules
`9300`–`10000`) and common setups.

| Value | From | `home` on `dengar`, `10.99.0.8/30` (n = 2) | What it is |
|---|---|---|---|
| link interface on the gateway | `wgpk_<puck>` | `wgpk_home` | the link, at the gateway's end |
| link interface on the puck | `wgpk_<gateway>` | `wgpk_dengar` | the link, at the puck's end |
| link addresses | `TPK_LINK`: gateway `+1`, puck `+2` | gateway `10.99.0.9`, puck `10.99.0.10` | the two ends of the link |
| jumps on the puck (egress, egress + LAN, LAN only) | `wgpke_<gateway>`, `wgpka_<gateway>`, `wgpkl_<gateway>`, UDP `51822 + 3n`, `51823 + 3n`, `51824 + 3n` | `wgpke_dengar` on `51828`, `wgpka_dengar` on `51829`, `wgpkl_dengar` on `51830` | `wgt`: what the gateway reaches in through (its jumps) |
| the puck-LAN jump on the puck | `wgpkp_<gateway>`, UDP `52014 + n` (past the 64 links' three each) | `wgpkp_dengar` on `52016` | `wgt`: the gateway's way into the puck's own LAN |
| jump addresses | `10.98.n.0/28`, a /30 per jump: puck `.1`, gateway `.2`; the LAN jumps `.5`, `.6` (egress + LAN), `.9`, `.10` (LAN only) and `.13`, `.14` (the puck's own LAN) | `10.98.2.1`, `10.98.2.2` | `wgt`: the ends of the reverse tunnels |
| the LAN, as clients reach it | `10.100.n.0/24` (`LAN_MAP`), mapped on the puck onto the /24 of the LAN it's on | `10.100.2.0/24`: the friend's `192.168.1.x` is `10.100.2.x` | the LAN jumps: what the LAN-only jump's routes are, whatever LAN the puck is on |
| the puck's own LAN, as clients reach it | `10.101.n.0/24` (`PUCK_MAP`), or `JUMP_PUCKLAN_MAP`; mapped on the puck onto its own LAN's /24 | `10.101.2.0/24`: the puck's `10.20.30.x` is `10.101.2.x` | the puck-LAN jump's routes |
| routing table | `260 + n` | `262` | `tpk`: the table that goes to the puck |
| rule priorities | `900 + 2n`, `901 + 2n` | `904`, `905` | `tpk`: the rule sending a listed client to the table, and the kill switch that drops its traffic when the first can't apply |
| kill switch | `tunnel-puck-killswitch-<puck>` | `tunnel-puck-killswitch-home` | `tpk`: its script and service on the gateway |

## Why Not Carry WireGuard over Cloudflare?

WireGuard is UDP only, and a Cloudflare Tunnel carries HTTP, WebSocket and
TCP. Wrapping one in the other needs a helper on every client, which phones
can't run. So client traffic takes the link through your gateway, and Cloudflare
carries only your SSH, well inside its free plan and rules.

## What the Tests Cover

**Exercised without hands:**
- **`tpk-ctl test`'s own checks:** the link both ways, each jump, the LAN map, and a
  client's way out leaving from the puck's IP. They pass on the Pi after each update, and on the OpenWrt pucks (most recently the
  GL.iNet, 2026-11-29).
- **The fail-closed pieces:**
  - wgt's rule that a jump that's down leaves its clients with nothing, never the
    gateway's IP. A puck's `wgt` routing is such a jump. `tools/trial.sh` runs that rule
    on the test gateway, but with a provider's jump, not a puck's.
  - On OpenWrt pucks, the exit's table drops what comes from an exit interface that
    doesn't have its chain yet, both what it would forward and what would reach the puck
    itself. Checked by the tests; on the GL, the forward drop at boot and the input drops'
    nftables syntax.

## Limits and Care

- **Speed:** your downloads are the friend's uploads, so their upload speed
  caps yours, and every request takes the longer path client → gateway → puck.
- **The friend's IP changes:** fine. The puck dials out again.
- **Other things that give you away:** IP, DNS and IPv6 are covered. WebRTC,
  the browser's time zone and language, location services and account history
  aren't; strict services (banks, streaming) look at them.
- **The friend:** to their ISP, this traffic is their household's. Let only
  clients you trust use it, and tell the friend what the box does.
