"""What a router's sync gives it, rendered here as two `uci batch` scripts that router.sh
applies as they are. UCI_BATCH: the kill switch's rules (wr_pucknet_ok, wr_tun_ok, wr_block,
the firewall's first three), the rules that send the LAN's traffic and the router's own DNS
to wrt's table (wr_lan, wr_lan6, wr_dns, wr_dns6), and the one that keeps pucknet's
addresses off it (wr_pucknet). TUNNEL_BATCH: each tunnel's interface and
peer, written whole from its config (keys too: the batch goes over ssh's stdin, as the
configs do), its place in the zone wr_tun, and the device network's ssh and ping rules.

Deterministic: UCI_BATCH is the same for every router and TUNNEL_BATCH follows from the
configs alone, so both are golden-tested (tests/golden/router/batch.txt, tunnel-batch.txt),
and what the box ends up with is pinned by tests/golden/router/. Every delete is preceded by
a set of the same thing, so no line can fail whatever the box has (uci batch's handling of a
failed line isn't relied on).

What stays on the box, and why:
- the kill switch's state (wr_block's `enabled`): the wrt helper switches it under its own
  lock, which sync holds while it runs, so router.sh reads it there and sets it after the
  batch; rendered here it could be stale by the time it lands;
- the comparison of the firewall before and after (no change: no commit, no reload) and the
  DNS mark's nftables file, which fw4 includes itself;
- which of the router's tunnels go (drop_tunnel: one that's up goes down first, and the
  tunnel in use becomes none) and whether a tunnel changed (the one in use comes up again):
  what the router has now is the box's to see;
- its guards, which stop a sync before anything is touched: a wg_* that isn't wrt's, a
  config that won't do, a tunnel sent without its sections.

wrt's table and DNS mark are router.sh's TABLE and MARK, read from it: one home for each."""

from __future__ import annotations

import os
import re
from typing import Iterable, List, Tuple

from ..const import PUCKNET_NET

Options = List[Tuple[str, str]]
PUCKNET_BELOW = 20               # wr_pucknet's priority: wrt's table's number less this (2580)

# Written whole each sync (and then put first): uci keeps them as they were for everything
# but the kill switch's state.
KILL_RULES: Tuple[Tuple[str, Options], ...] = (
    ("wr_block", [("name", "wrt: kill switch, the LAN anywhere but a tunnel"), ("src", "lan"), ("dest", "*"),
                  ("proto", "all"), ("target", "REJECT")]),
    ("wr_tun_ok", [("name", "wrt: the LAN into a tunnel"), ("src", "lan"), ("dest", "wr_tun"), ("proto", "all"),
                   ("target", "ACCEPT")]),
    # pucknet, the link between the boxes (openwrt-lib.sh's owrt_pucknet makes its zone):
    # the LAN reaches the boxes cabled to this one with the kill switch on, too.
    ("wr_pucknet_ok", [("name", "wrt: the LAN into pucknet"), ("src", "lan"), ("dest", "pucknet"), ("proto", "all"),
                       ("target", "ACCEPT")]),
)
GONE_FIREWALL = (("wr_block_up", "rule"),)       # an older wrt's


def router_constant(scripts: str, name: str) -> str:
    """<name>=<value> at the start of a line in router.sh (TABLE, MARK)."""
    with open(os.path.join(scripts, "router.sh"), encoding="utf-8") as f:
        m = re.search(rf"^{name}=(\S+)", f.read(), re.M)
    if not m:
        raise ValueError(f"router.sh has no {name}=")
    return m.group(1)


def _q(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _gone(ref: str, kind: str) -> List[str]:
    return [f"set {ref}={kind}", f"delete {ref}"]


def network_rules(table: str, mark: str) -> Tuple[Tuple[str, str, Options, Tuple[str, ...]], ...]:
    """(section, kind, its options, options it mustn't have): what arrives from the LAN looks
    up wrt's table first (by incoming interface, not source: the router's own replies to the
    LAN carry a LAN address too), IPv6 the same; and the router's own DNS, marked by fw4,
    looks it up too, just ahead."""
    lan: Options = [("in", "lan"), ("lookup", table), ("priority", table)]
    dns: Options = [("mark", mark), ("lookup", table), ("priority", str(int(table) - 1))]
    # pucknet's addresses stay off the tunnels, ahead of both: the boxes cabled to this one,
    # and a LAN device's replies to them (NETWORKS.md).
    pn: Options = [("dest", PUCKNET_NET), ("lookup", "main"), ("priority", str(int(table) - PUCKNET_BELOW))]
    return (("wr_pucknet", "rule", pn, ("in", "src")),
            ("wr_lan", "rule", lan, ("src",)), ("wr_lan6", "rule6", lan, ("src",)),
            ("wr_dns", "rule", dns, ()), ("wr_dns6", "rule6", dns, ()))


def rules_batch(scripts: str) -> str:
    """The uci batch script for a sync (see the module's docstring)."""
    table, mark = router_constant(scripts, "TABLE"), router_constant(scripts, "MARK")
    lines: List[str] = []
    for sec, kind in GONE_FIREWALL:
        lines += _gone(f"firewall.{sec}", kind)
    for sec, opts in KILL_RULES:
        ref = f"firewall.{sec}"
        lines += _gone(ref, "rule") + [f"set {ref}=rule"] + [f"set {ref}.{k}={_q(v)}" for k, v in opts]
    # The firewall's first three, so no rule or forwarding of the router's own lets the LAN out
    # ahead of them.
    lines += ["reorder firewall.wr_block=0", "reorder firewall.wr_tun_ok=0", "reorder firewall.wr_pucknet_ok=0"]
    for sec, kind, opts, unwanted in network_rules(table, mark):
        ref = f"network.{sec}"
        lines.append(f"set {ref}={kind}")                       # in place where it is
        lines += [f"set {ref}.{k}={_q(v)}" for k, v in opts]
        for k in unwanted:
            lines += [f"set {ref}.{k}=x", f"delete {ref}.{k}"]
    return "".join(x + "\n" for x in lines)


# --- the tunnels (TUNNEL_BATCH) ---

def val(text: str, key: str) -> str:
    """router.sh's val: <key>'s first value (`key = value` at a line's start), trailing space trimmed."""
    for line in text.replace("\r", "").splitlines():
        m = re.match(rf"{re.escape(key)} *= *(.*)$", line)
        if m:
            return m.group(1).rstrip()
    return ""


def vals(text: str, key: str) -> List[str]:
    """router.sh's vals: every value of every <key> line, comma lists split."""
    out: List[str] = []
    for line in text.replace("\r", "").splitlines():
        m = re.match(rf"{re.escape(key)} *= *(.*)$", line)
        if m:
            out += [x.strip(" ") for x in m.group(1).split(",") if x.strip(" ")]
    return out


DEVNET = (("wr_devnet_ssh", "tcp", "22"), ("wr_devnet_ping", "icmp", "-"))


def tunnel_lines(name: str, desc: str, conf: str, table: str) -> List[str]:
    """One tunnel's interface and peer, written whole (in the order uci then keeps), and its
    place in the zone wr_tun. Its routes go into wrt's own table, never the main one."""
    i, p = f"network.{name}", f"network.{name}_peer"
    out = _gone(i, "interface") + _gone(p, f"wireguard_{name}")
    out += [f"set {i}=interface", f"set {i}.proto=wireguard",
            f"set {i}.auto=0",                       # wrt use (and wrt-tunnel at boot) brings one up
            f"set {i}.private_key={_q(val(conf, 'PrivateKey'))}"]
    out += [f"add_list {i}.addresses={_q(a)}" for a in vals(conf, "Address")]
    out += [f"add_list {i}.dns={_q(d)}" for d in vals(conf, "DNS")]
    if val(conf, "MTU"):
        out.append(f"set {i}.mtu={_q(val(conf, 'MTU'))}")
    out += [f"set {p}=wireguard_{name}", f"set {p}.description={_q('wrt: ' + (desc or name))}",
            f"set {p}.public_key={_q(val(conf, 'PublicKey'))}"]
    if val(conf, "PresharedKey"):
        out.append(f"set {p}.preshared_key={_q(val(conf, 'PresharedKey'))}")
    endpoint = val(conf, "Endpoint")
    if endpoint:
        host = endpoint.rsplit(":", 1)[0] if ":" in endpoint else endpoint
        host = host[1:] if host.startswith("[") else host           # an IPv6 endpoint is [address]:port
        host = host[:-1] if host.endswith("]") else host
        out += [f"set {p}.endpoint_host={_q(host)}", f"set {p}.endpoint_port={_q(endpoint.rsplit(':', 1)[-1])}"]
    out += [f"add_list {p}.allowed_ips={_q(a)}" for a in vals(conf, "AllowedIPs")]
    out += [f"set {p}.route_allowed_ips=1", f"set {i}.ip4table={table}", f"set {i}.ip6table={table}"]
    if val(conf, "PersistentKeepalive"):
        out.append(f"set {p}.persistent_keepalive={_q(val(conf, 'PersistentKeepalive'))}")
    # Once in the zone's list, at its end: added, then every copy taken out, then added (no
    # line can fail, and a second sync leaves the list as it was).
    zone = "firewall.wr_tun_zone.network"
    out += [f"add_list {zone}={name}", f"del_list {zone}={name}", f"add_list {zone}={name}"]
    return out


def tunnel_batch(tunnels: List[Tuple[str, str, str]], scripts: str) -> str:
    """The uci batch for a sync's tunnels (name, description, config), in name order as the
    router lists its copies, and the device networks' way in: ssh and ping into the router
    through a tunnel, from every device network its configs' `# device-network:` lines name
    (each server has its own, 10.9.S.0/24), as wgt's devices reach each other, so it works on
    whichever server it's connected to. A config with none (a provider's) adds nothing; with
    none at all there is no rule. Which of the router's own tunnels go is the box's
    (drop_tunnel): what it has now is live."""
    table = router_constant(scripts, "TABLE")
    lines: List[str] = []
    ordered = sorted(tunnels, key=lambda t: t[0].encode())
    for name, desc, conf in ordered:
        lines += tunnel_lines(name, desc, conf, table)
    nets = device_networks(conf for _, _, conf in ordered)
    for sec, proto, port in DEVNET:
        ref = f"firewall.{sec}"
        lines += _gone(ref, "rule")
        if not nets:
            continue
        lines += [f"set {ref}=rule", f"set {ref}.name={_q(f'wrt: {proto} from the device networks')}",
                  f"set {ref}.src=wr_tun"]
        lines += [f"add_list {ref}.src_ip={_q(net)}" for net in nets]
        lines.append(f"set {ref}.proto={proto}")
        lines.append(f"set {ref}.icmp_type=echo-request" if port == "-" else f"set {ref}.dest_port={port}")
        lines.append(f"set {ref}.target=ACCEPT")
    return "".join(x + "\n" for x in lines)


def device_networks(confs: Iterable[str]) -> List[str]:
    """Every network the configs' `# device-network:` lines name, once each, in order."""
    found: List[str] = []
    for conf in confs:
        for m in re.finditer(r"^# device-network: *(.*?) *$", conf, re.M):
            for net in re.split(r"[, ]+", m.group(1)):
                if net and net not in found:
                    found.append(net)
    return found
