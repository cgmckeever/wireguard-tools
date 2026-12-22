# tunnel-puck: Troubleshooting

For the steps in the [tunnel-puck README](README.md).

| Symptom | Look at |
|---|---|
| `test` says `via the link to ...` at home | `SSH_LAN` didn't answer: is the puck on, and does `ssh SSH_LAN true` work without a prompt? |
| `test` says `via SSH_CLOUDFLARE` | the links are down; you're in through the emergency door. The rows below say why |
| `can't reach <puck>: SSH_LAN ... didn't answer, nor did its links` | away from home, every link is down and there's no emergency door: the friend power-cycles the puck. At home: is `SSH_LAN` right? |
| `which gateway? tpk-ctl <puck>.<gateway> ...` | the puck serves several gateways and there's no terminal to ask on: name one, or set `TPK_GATEWAY` |
| `is the same gateway as ...: one settings file per gateway` | two of the puck's gateway files point at one server: remove one (`gateway remove`, or delete the file if it was never built) |
| `also has TPK_LINK ..., and on the puck they must differ` | a gateway file copied from another: empty its `TPK_LINK` (and `PUCK_PORT`), and `link` picks new ones |
| the puck can't be reached at all | with the door: is the tunnel Healthy in the dashboard, your email in the Access policy, is `cloudflared` installed on this computer? Without it: the friend power-cycles the puck |
| `This changes the gateway ... Continue? (no terminal to answer on: no)`, then `stopped; nothing more was changed on <gateway>` | run it in a terminal (it asks 1) yes / 2) no; Enter is no), or `TPK_YES=1` once the person has agreed |
| `10.99.0.x/30 is already used here` or `port ... in use` | something else on the gateway has them: empty `TPK_LINK` (or `PUCK_PORT`), and `link` picks a free one |
| FAIL `wgpk_<gateway> has no recent handshake` | **[Gateway]** is `PUCK_PORT/udp` open (`ss -ulpn`, ufw, the provider's firewall)? **[Puck]** does `GATEWAY_HOST` resolve? Then `bin/tpk-ctl link` again |
| **[Puck]** `wg-quick@wgpk_<gateway>` keeps restarting | `journalctl -u wg-quick@wgpk_<gateway> -n 20`: `no default route yet` is no network; a failed lookup is `GATEWAY_HOST` |
| `wgt jump add` fails | **[Gateway]** `wg show wgpk_<puck>` (the link first: a recent handshake?), then `wg show px-JUMP_CODE` (it exists only while a device uses the jump); **[Puck]** `sudo wg show wgpke_<gateway>`. Then `TPK_RENEW=1 bin/tpk-ctl <puck>.<gateway> exit` (new rtun keys) |
| `the puck's rtun exists but <gateway> has no jump` | `TPK_RENEW=1 bin/tpk-ctl <puck>.<gateway> exit` |
| `tpk`: handshake, but no internet on the client | **[Gateway]** `ip rule` (this puck's rules, [Fixed values](README.md#fixed-values)), `ip route show table <the puck's table>` ([Fixed values](README.md#fixed-values)); **[Puck]** `sudo iptables -t nat -L -v`, `journalctl -u wg-quick@wgpk_<gateway>` (its `tunnel-puck-exit:` line names the uplink) |
| `tpk`: sites load, names don't resolve | **[Puck]** `systemctl status unbound`; **[Gateway]** `iptables -t nat -L PREROUTING -v` |
| large pages hang | MTU: keep each client config's `MTU` at 1280 or below. The jump runs inside the link, so a larger packet is split in two, and behind a busy NAT that can drop the speed to a few Mbit/s |
| a client shows the gateway's IP | `tpk`: is it in `CLIENT_IPS`? `systemctl status tunnel-puck-killswitch-<puck>`. `wgt`: is the config named `<code>.<device>`? |
| FAIL `the LAN-only jump <code> sends <routes> into the puck, not its LAN as 10.100.n.0/24` | an older tunnel-puck set the jump's routes to the puck's LAN itself: `bin/tpk-ctl <puck>.<gateway> exit` moves them to the link's fixed `10.100.n.0/24`, which the puck maps onto whatever LAN it's on |
| INFO `the LAN-only jump ... sends 10.100.n.0/24 into the puck, which has no LAN right now` | its uplink has no IPv4 address yet (`test`'s `uplink:` line); the jump's routes are right, and reach the LAN once it has one |
| FAIL `the puck-LAN jump <code> sends <routes> into the puck, not its LAN as <map>` | `JUMP_PUCKLAN_MAP` changed since the jump was added: `bin/tpk-ctl <puck>.<gateway> exit` moves its routes to the map |
| INFO `the puck-LAN jump ... sends <map> into the puck, which has no LAN right now` | the router's `lan` network has no IPv4 address (`ubus call network.interface.lan status`) |
| a `-p` config connects but reaches nothing behind the puck | **[Puck]** `logread -e tunnel-puck-exit` (`wgpkp_<gateway> -> br-lan, LAN ... reachable`), `ip rule show pref 2590` (the reply rule: without it a wrt router sends the replies into its own tunnel); the computer behind it answers on its LAN address from the puck itself (`ping` it there) |
| FAIL `wgt jump routes <code> gave nothing` | the LAN-only jump isn't on the gateway (`exit` adds it), or wgt there is older than routes-only jumps: `bin/wgt-ctl <gateway> pull` |
| traffic stops after the puck changes networks | **[Puck]** `journalctl -t tunnel-puck-exit -n 20` (OpenWrt: `logread -e tunnel-puck-exit`) shows each move; if none, reboot the puck |
| with the LAN: some LAN addresses don't answer | the friend's LAN overlaps the client's own network (a café on `192.168.1.0/24` too), a subnet of `WG_IF`, or the link's addresses ([Fixed values](README.md#fixed-values)). Try the client from another network |
| the puck restarts by itself (`bin/tpk-ctl <puck> ssh uptime` shows less than it should) | first its power: a wall adapter of its own, not a computer's or a hub's USB port, which can dip as the radios start |
| OpenWrt: `netifd doesn't have WireGuard yet` | run `bin/tpk-ctl init` (it restarts the router's network once), then the step again |
| OpenWrt: `apk` can't read its package lists | the clock is at the image's build date (no battery): `init` and `link` set it from your computer's, then from a time server; by hand, `ntpd -n -q -p pool.ntp.org` |
| OpenWrt: no DHCP on the LAN, `unable to set dhcp-range` | the LAN has no prefix (a /32): `uci set network.lan.ipaddr=<address>/24; uci commit network; reload_config` |
| OpenWrt: a fresh router at `192.168.1.1` answers as your home router | the same subnet as home: reach it at its IPv6 link-local address over the cable (`ssh root@fe80::...%<interface>`), then move its LAN |
| OpenWrt: a Wi-Fi station, or one of Travelmate's own entries, shows disabled in LuCI | Travelmate switches off the stations it isn't using, and the router's own entries for networks not in `wifi.conf` are off while the list is in charge: as meant. `wifi remove all` puts the router's own as they were (not after a `wifi edit` sync, which keeps in `wifi.conf` the ones you chose and deletes the router's entries) |
| `wifi sync`: `... lists no networks: a sync would take every one off the box` | the list has only comments (the example, unedited): put your networks in it, or `wifi remove all` to mean no Wi-Fi |
| `wifi add`: `no password on stdin ... (it ended)` or `an empty password ...` | give the password at the prompt (or one line on stdin); an open network takes `--open` |
| OpenWrt: the links stay down after a reboot | LuCI, System > Startup: is `tunnel-puck` enabled (and not stopped)? Its Start brings them up. One gateway's only: `tpk-ctl status` shows it as `link off` or `clients off`: switched off on the puck's Tunnel Puck page, kept through reboots; its **Enable link** / **Enable clients** button (or `tunnel-puck-gateway <gateway> on` on the router) brings it back |
| `test` says INFO … switched off on the puck | as meant: **Disable link** or **Disable clients** on the puck's page; `test` skips what's off |
| OpenWrt: after `port wan` the cable doesn't reach the router | as meant: reach it through the link (`bin/tpk-ctl test` says `via the link to ...`), and `port lan` puts the port back |
| OpenWrt: the Wi-Fi uplink is gone after `init` | `wifi up` on the router (a network restart can leave the stations down; current `init` runs it) |
