"""Routing, NAT and firewall rules, as shell lines: one source for wg0's
PostUp/PostDown, rollback, live changes and the tests.

How it fits together (see README "How it works"):
- WARP: RT_TABLE always holds "default dev warp" with a blackhole fallback;
  one policy rule per family, `from <subnet> lookup RT_TABLE`, sends the
  subnet there unless a config's own rule (below) says otherwise.
- Jump <code> with index n: client table 200+n (default dev wx-<code>,
  blackhole fallback) chosen by one rule per client address; jump table
  230+n (default dev px-<code>, blackhole) chosen by the fwmark of the jump's
  WARP tunnel. All of it lives in wg0's hooks, so a jump that is down blocks
  its clients instead of leaking them.
- A config without warp in its name skips our WARP: its rule picks the plain
  way out. A jump config's rule points at the jump table (px, NATed like any
  way out); a host config gets `lookup main`
  plus a blackhole rule behind it, so a missing main route (IPv6 on an
  IPv4-only server) stops there rather than falling through to WARP's rule.
- A routes-only jump (exits.routes) carries only some subnets of its configs
  (WARP off, all of them): a rule per subnet to the jump table, ahead of the
  same two rules a plain host config gets. Its internet leaves from this
  server; while the jump is down, its subnets hit the jump table's blackhole.

Per client, then, the way out is exit (host | jump) x WARP (on | off):

             WARP on                       WARP off
  host       RT_TABLE (the subnet's rule)  main (this server's IP)
  jump       client table 200+n (wx)       jump table 230+n (px)

Static device addresses (the server's own device network, 10.9.S.0/24 for its number
S; see devices.py): wg0 holds the network's first address, so the server's own
connections to a device use it. The fixed part is here: the chains and what leads
to them, and a rule making an address with no config in use unreachable rather than
a packet for a way out. The chains' rules are the device watchdog's. A server with
no number has no device network: none of that but the filter chains (groups still
say who reaches the server, and nothing passes between devices).

Every line is idempotent, and "down" undoes "up", in reverse order. wg0.conf embeds
them, so a change here restarts wg0 at the next setup (tests/golden pins the text)."""

from __future__ import annotations

import re
from typing import Iterable, List, Sequence, Tuple

from .config import Config
from .const import (
    BLACKHOLE_METRIC,
    DEVICE_CHAIN,
    DEVICE_PEER_CHAIN,
    DEVICE_RULE_PRIO,
    DEVICE_SERVER_CHAIN,
    DEVICE_SOURCE_CHAIN,
    DIRECT_STOP_PRIO,
    EXIT_MARK_BASE,
    EXIT_MARK_PRIO,
    EXIT_PTABLE_BASE,
    EXIT_ROUTE_PRIO,
    EXIT_RULE_PRIO,
    EXIT_TABLE_BASE,
    WARP_RULE_PRIO,
)
from .store import Client, Exit, Snapshot, name_warp

IptRule = Tuple[str, str, str, str]   # command, table, chain, rule
RuleSpec = Tuple[str, str]            # family, an `ip rule` spec


def exit_wtable(e: Exit) -> int:
    """The exit's client table: its clients' traffic, out through its WARP (wx)."""
    return EXIT_TABLE_BASE + e.idx


def exit_ptable(e: Exit) -> int:
    """The exit's jump table: its WARP tunnel's packets, out through the jump (px)."""
    return EXIT_PTABLE_BASE + e.idx


def exit_mark(e: Exit) -> int:
    """The fwmark on the exit's WARP packets, which picks its jump table."""
    return EXIT_MARK_BASE + e.idx


def out_ifs(cfg: Config, pub_if: str, exits: Sequence[Exit]) -> List[str]:
    """Every way out: WARP, the public interface, each jump's WARP tunnel
    and (for its WARP-off clients) its jump tunnel."""
    out = [cfg.WARP_IF, pub_if]
    for e in exits:
        out += exit_ifs(e)
    return out


def exit_ifs(e: Exit) -> List[str]:
    """A jump's ways out: its WARP tunnel, and its jump tunnel (WARP-off clients)."""
    return [e.wx, e.px]


def exit_ipt_rules(cfg: Config, e: Exit) -> List[IptRule]:
    """A jump's NAT/forwarding rules: through its WARP, and (IPv4) through the jump."""
    return ipt_rules_via(cfg, e.wx) + ipt_rules_via(cfg, e.px, v4_only=True)


def rule_spec(cfg: Config, family: str) -> str:
    return f"from {cfg.family_net(family)} lookup {cfg.RT_TABLE} priority {WARP_RULE_PRIO}"


def warp_route(cfg: Config) -> List[str]:
    """RT_TABLE's default route(s) out through warp (in wg0's PostUp and warp.conf's)."""
    return [f"{f} route replace default dev {cfg.WARP_IF} table {cfg.RT_TABLE}" for f in cfg.families()]


def ipt_rules_for(cfg: Config, cmd: str, out_if: str) -> List[IptRule]:
    """The NAT/forwarding rules for one family (iptables|ip6tables) and way out."""
    net = cfg.family_net(cmd)
    wg = cfg.WG_IF
    return [
        (cmd, "nat", "POSTROUTING", f"-s {net} -o {out_if} -j MASQUERADE"),
        (cmd, "filter", "FORWARD", f"-i {wg} -o {out_if} -j ACCEPT"),
        (cmd, "filter", "FORWARD", f"-i {out_if} -o {wg} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"),
        (cmd, "mangle", "FORWARD", f"-o {out_if} -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu"),
    ]


def ipt_rules(cfg: Config, pub_if: str, exits: Sequence[Exit]) -> List[IptRule]:
    """Firewall rules for every way out (each matches only its own -o, so all
    can stay in place), plus the WireGuard port. Inserted (-I) so ufw/Docker
    DROP policies can't shadow them."""
    found: List[IptRule] = []
    v4_only = {e.px for e in exits}   # jump tunnels carry IPv4 only
    for cmd in ("iptables", "ip6tables"):
        if cmd == "ip6tables" and not cfg.ipv6:
            continue
        for out_if in out_ifs(cfg, pub_if, exits):
            if cmd == "iptables" or out_if not in v4_only:
                found += ipt_rules_for(cfg, cmd, out_if)
    # The WireGuard port, for each family clients may reach it by (an IPv6 endpoint, or a
    # name with an AAAA record, on a host whose ip6tables INPUT drops).
    for cmd in ("iptables", "ip6tables") if cfg.ipv6 else ("iptables",):
        found.append((cmd, "filter", "INPUT", f"-p udp --dport {cfg.WG_PORT} -j ACCEPT"))
    return found + device_ipt_rules(cfg)


def device_chains(cfg: Config) -> List[Tuple[str, str, str]]:
    """The chains the device rules use: command, table, chain. The forwards' (nat) only
    with a device network."""
    found = [("iptables", "nat", DEVICE_CHAIN), ("iptables", "nat", DEVICE_SOURCE_CHAIN)] if cfg.device_net else []
    found += [("iptables", "filter", DEVICE_PEER_CHAIN), ("iptables", "filter", DEVICE_SERVER_CHAIN)]
    if cfg.ipv6:
        found.append(("ip6tables", "filter", DEVICE_SERVER_CHAIN))
    return found


def device_ipt_rules(cfg: Config) -> List[IptRule]:
    """What leads to the device chains. Everything between devices goes to the
    peer chain, and everything for the server's tunnel addresses to the server
    chain. Both end in a refusal, and the watchdog inserts what the groups allow
    above it, so an empty chain refuses (replies to the server's own connections
    pass). Only the tunnel addresses are guarded: anything listening on the server's
    other addresses (its public IP, warp's) stays reachable from any device, even
    where a provider's firewall would block the internet from it. Listed refusal
    first, as each rule goes in on top of the chain: live.ipt_count compares the text."""
    wg, net = cfg.WG_IF, cfg.device_net
    established = "-m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"
    found: List[IptRule] = [
        ("iptables", "nat", "PREROUTING", f"-d {net} -i {wg} -j {DEVICE_CHAIN}"),
        ("iptables", "nat", "OUTPUT", f"-d {net} -j {DEVICE_CHAIN}"),
        ("iptables", "nat", "POSTROUTING", f"-o {wg} -m conntrack --ctstate DNAT -j {DEVICE_SOURCE_CHAIN}"),
    ] if net else []
    found += [
        ("iptables", "filter", DEVICE_PEER_CHAIN, "-j REJECT --reject-with icmp-port-unreachable"),
        ("iptables", "filter", "FORWARD", f"-i {wg} -o {wg} -j {DEVICE_PEER_CHAIN}"),
        ("iptables", "filter", DEVICE_SERVER_CHAIN, "-j REJECT --reject-with icmp-port-unreachable"),
        ("iptables", "filter", DEVICE_SERVER_CHAIN, established),
        ("iptables", "filter", "INPUT", f"-d {cfg.server_ip}/32 -i {wg} -j {DEVICE_SERVER_CHAIN}"),
    ]
    if net:
        found.append(("iptables", "filter", "INPUT", f"-d {cfg.device_server_ip}/32 -i {wg} -j {DEVICE_SERVER_CHAIN}"))
    if cfg.ipv6:   # IPv6 has no static addresses: nothing passes between devices
        found += [
            ("ip6tables", "filter", "FORWARD", f"-i {wg} -o {wg} -j REJECT --reject-with icmp6-port-unreachable"),
            ("ip6tables", "filter", DEVICE_SERVER_CHAIN, "-j REJECT --reject-with icmp6-port-unreachable"),
            ("ip6tables", "filter", DEVICE_SERVER_CHAIN, established),
            ("ip6tables", "filter", "INPUT", f"-d {cfg.p6}::1/128 -i {wg} -j {DEVICE_SERVER_CHAIN}"),
        ]
    return found


def device_rule_text(cfg: Config) -> str:
    """How `ip rule` prints device_rule."""
    return f"to {cfg.device_net} iif {cfg.WG_IF} unreachable"


def device_rule(cfg: Config) -> str:
    """With a device network: an address in it with no config in use is unreachable."""
    return f"iif {cfg.WG_IF} to {cfg.device_net} priority {DEVICE_RULE_PRIO} unreachable"


def ipt_rules_via(cfg: Config, out_if: str, v4_only: bool = False) -> List[IptRule]:
    """The NAT/forwarding rules for one way out (both families, unless <v4_only>)."""
    rules = ipt_rules_for(cfg, "iptables", out_if)
    if cfg.ipv6 and not v4_only:
        rules += ipt_rules_for(cfg, "ip6tables", out_if)
    return rules


def ipt_cmds(rules: Iterable[IptRule], up: bool) -> List[str]:
    """Firewall rules as idempotent shell lines that add (<up>) or remove them. -w: wait
    for the xtables lock (Docker, ufw or fail2ban holding it would fail the hook)."""
    if up:
        return [f"{x} -w -t {t} -C {c} {r} 2>/dev/null || {x} -w -t {t} -I {c} {r}" for x, t, c, r in rules]
    return [f"while {x} -w -t {t} -C {c} {r} 2>/dev/null; do {x} -w -t {t} -D {c} {r} || break; done"
            for x, t, c, r in rules]


def _rule_del(family: str, spec: str) -> str:
    """Remove every copy of a policy rule (none is fine)."""
    return f"while {family} rule del {spec} 2>/dev/null; do :; done"


def _rule_replace(family: str, spec: str) -> str:
    """A policy rule, exactly once."""
    return f"{_rule_del(family, spec)}; {family} rule add {spec}"


def _table_routes(cfg: Config, family: str, table: object, dev: str) -> List[str]:
    """A WARP table's routes: replies to the clients on wg0, out through <dev> (optional:
    it may be down) and a blackhole fallback."""
    return [f"{family} route replace {cfg.family_net(family)} dev {cfg.WG_IF} table {table}",
            f"{family} route replace default dev {dev} table {table} 2>/dev/null || true",
            f"{family} route replace blackhole default metric {BLACKHOLE_METRIC} table {table}"]


def warp_rule_cmds(cfg: Config, on: bool) -> List[str]:
    """Add (on) or remove (off) the policy rules sending client
    traffic to RT_TABLE."""
    return [(_rule_replace if on else _rule_del)(f, rule_spec(cfg, f)) for f in cfg.families()]


def hook_expectations(cfg: Config, snap: Snapshot, pub_if: str) -> List[Tuple[str, str, str, str]]:
    """What wg0's PostUp leaves running, read from its own lines, so a line added
    there is checked without anyone remembering to: (family, "rule" or a table,
    the text `ip` prints for it, the interface it needs or ""). Firewall lines
    are ipt_rules' (which they come from)."""
    found: List[Tuple[str, str, str, str]] = []
    for line in hook_cmds(cfg, snap, pub_if, up=True):
        soft = line.endswith("2>/dev/null || true")
        added = line.rsplit("; ", 1)[-1].replace(" 2>/dev/null || true", "")
        route = re.fullmatch(r"(ip(?: -6)?) route replace (.*) table (\S+)", added)
        rule = re.fullmatch(r"(ip(?: -6)?) rule add (.*)", added)
        if route:
            family, what, table = route.groups()
            dev = re.search(r" dev (\S+)", what)
            optional = dev.group(1) if soft and dev else ""
            found.append((family, table, what.split(" metric ")[0], optional))
        elif rule:
            found.append((rule.group(1), "rule", _rule_as_printed(rule.group(2)), ""))
    return found


def _rule_as_printed(spec: str) -> str:
    """An `ip rule add` spec as `ip rule show` prints it: "<priority>:\t<rule>"."""
    words = spec.split()
    at = words.index("priority")
    priority, rest = words[at + 1], words[:at] + words[at + 2:]
    text = " ".join(rest)
    if rest[0] == "fwmark":
        return f"{priority}:\tfrom all fwmark {int(rest[1]):#x} {' '.join(rest[2:])}"
    if rest[0] == "iif":
        return f"{priority}:\tfrom all to {rest[3]} iif {rest[1]} {' '.join(rest[4:])}"
    return f"{priority}:\t" + re.sub(r"/(32|128)\b", "", text)


def client_table(snap: Snapshot, client: Client) -> str:
    """The routing table a config's own rule points at ("" for none: the
    subnet's WARP rule). A routes-only jump's config: main, as for a plain host
    config (its subnets' rules point at the jump table: client_rules)."""
    off = not name_warp(client.name)
    if client.exit:
        e = snap.exit(client.exit)
        if e is None:
            return ""
        if snap.client_routes(client):
            return "main"
        return str(exit_ptable(e) if off else exit_wtable(e))
    return "main" if off else ""


def client_rules(cfg: Config, snap: Snapshot, client: Client) -> List[RuleSpec]:
    """The policy rules sending one config's addresses (ip, ip6) to its way out
    (client_table), in the order they go in. One whose way out is main also gets a
    blackhole rule right behind, so it can't reach WARP's rule, and that goes in
    first; a routes-only jump's config gets its subnets' rules (IPv4) ahead of
    main, going in before it. Equal lists mean the same way out."""
    table = client_table(snap, client)
    if not table or not client.ip:
        return []
    routes = snap.client_routes(client)
    e = snap.exit(client.exit) if routes else None
    out: List[RuleSpec] = []
    for f in cfg.families():
        a = f"{cfg.ip6_of(client.ip)}/128" if f == "ip -6" else f"{client.ip}/32"
        if table == "main":
            out.append((f, f"from {a} priority {DIRECT_STOP_PRIO} blackhole"))
        if e is not None and f == "ip":
            out += [(f, f"from {a} to {net} lookup {exit_ptable(e)} priority {EXIT_ROUTE_PRIO}") for net in routes]
        out.append((f, f"from {a} lookup {table} priority {EXIT_RULE_PRIO}"))
    return out


def rule_cmds(specs: Sequence[RuleSpec], up: bool, keep: Sequence[RuleSpec] = ()) -> List[str]:
    """Policy rules added (<up>) in their order, or removed, each family's in reverse,
    but for those in <keep> (a config's new way out shares them).

    Adding never deletes first (the kernel refuses an identical rule), so
    re-applying live rules (setup, rotate) leaves no moment in which the client
    falls through to another way out."""
    if up:
        return [f"{f} rule add {spec} 2>/dev/null || true" for f, spec in specs]
    out: List[str] = []
    for fam in dict.fromkeys(f for f, _ in specs):
        out += [_rule_del(f, spec) for f, spec in reversed(specs) if f == fam and (f, spec) not in keep]
    return out


def client_rule_cmds(cfg: Config, snap: Snapshot, client: Client, up: bool) -> List[str]:
    """One config's rules (client_rules) added (<up>) or removed."""
    return rule_cmds(client_rules(cfg, snap, client), up)


def jump_table_cmds(cfg: Config, e: Exit) -> List[str]:
    """The jump table's routes (idempotent: safe to re-run live): out through
    the jump tunnel, a blackhole fallback, and for WARP-off clients, who use
    this table too, replies to other clients on wg0 and an IPv6 blackhole
    (jump tunnels carry IPv4 only)."""
    t = exit_ptable(e)
    out = [f"ip route replace default dev {e.px} table {t} 2>/dev/null || true",
           f"ip route replace blackhole default metric {BLACKHOLE_METRIC} table {t}"]
    for fam in cfg.families():
        out.append(f"{fam} route replace {cfg.family_net(fam)} dev {cfg.WG_IF} table {t}")
        if fam == "ip -6":
            out.append(f"{fam} route replace blackhole default metric {BLACKHOLE_METRIC} table {t}")
    return out


def exit_hook_cmds(cfg: Config, snap: Snapshot, e: Exit, up: bool) -> List[str]:
    """One exit's part of wg0's PostUp (<up>) or PostDown: its tables with blackhole fallbacks, the
    fwmark rule sending its WARP tunnel's packets through the jump, and its
    clients' rules (its firewall rules come with ipt_rules)."""
    wtable, jump_table = exit_wtable(e), exit_ptable(e)
    mark_rule = f"fwmark {exit_mark(e)} lookup {jump_table} priority {EXIT_MARK_PRIO}"
    out: List[str] = []
    if up:
        out += jump_table_cmds(cfg, e)
        out.append(_rule_replace("ip", mark_rule))
        for fam in cfg.families():
            out += _table_routes(cfg, fam, wtable, e.wx)
        for c in snap.exit_clients(e.code):
            out += client_rule_cmds(cfg, snap, c, up=True)
    else:
        for c in snap.exit_clients(e.code):
            out += client_rule_cmds(cfg, snap, c, up=False)
        for fam in reversed(cfg.families()):
            out.append(f"{fam} route flush table {wtable} 2>/dev/null || true")
        out.append(_rule_del("ip", mark_rule))
        for fam in reversed(cfg.families()):
            out.append(f"{fam} route flush table {jump_table} 2>/dev/null || true")
    return out


def hook_cmds(cfg: Config, snap: Snapshot, pub_if: str, up: bool) -> List[str]:
    """wg0's PostUp (<up>) or PostDown. warp's route is optional here (warp may
    be down; its own PostUp adds it)."""
    rt, wg, warp = cfg.RT_TABLE, cfg.WG_IF, cfg.WARP_IF
    out: List[str] = []
    if up:
        for f in cfg.families():
            out += _table_routes(cfg, f, rt, warp)
        out += warp_rule_cmds(cfg, True)
        out += [f"{x} -w -t {t} -N {c} 2>/dev/null || true" for x, t, c in device_chains(cfg)]
        out += ipt_cmds(ipt_rules(cfg, pub_if, snap.exits), up=True)
        if cfg.device_net:
            out.append(_rule_replace("ip", device_rule(cfg)))
        for e in snap.exits:
            out += exit_hook_cmds(cfg, snap, e, up=True)
        for c in snap.direct_clients():
            out += client_rule_cmds(cfg, snap, c, up=True)
    else:
        for c in reversed(snap.direct_clients()):
            out += client_rule_cmds(cfg, snap, c, up=False)
        for e in reversed(snap.exits):
            out += exit_hook_cmds(cfg, snap, e, up=False)
        if cfg.device_net:
            out.append(_rule_del("ip", device_rule(cfg)))
        out += ipt_cmds(reversed(ipt_rules(cfg, pub_if, snap.exits)), up=False)
        for cmd, table, chain in reversed(device_chains(cfg)):
            out.append(f"{cmd} -w -t {table} -F {chain} 2>/dev/null || true")
            out.append(f"{cmd} -w -t {table} -X {chain} 2>/dev/null || true")
        out += list(reversed(warp_rule_cmds(cfg, False)))
        for f in reversed(cfg.families()):
            out.append(f"{f} route del blackhole default metric {BLACKHOLE_METRIC} table {rt} 2>/dev/null || true")
            out.append(f"{f} route del default dev {warp} table {rt} 2>/dev/null || true")
            out.append(f"{f} route del {cfg.family_net(f)} dev {wg} table {rt} 2>/dev/null || true")
    return out
