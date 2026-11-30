"""The firewall and routing rules a router's sync gives it, rendered here as one `uci batch`
script (UCI_BATCH) that router.sh applies as it is: the kill switch's two rules (wr_tun_ok,
wr_block, the firewall's first two), and the rules that send the LAN's traffic and the
router's own DNS to wrt's table (wr_lan, wr_lan6, wr_dns, wr_dns6).

Deterministic and state-free: the same script for every router, so it's golden-tested
(tests/golden/router/batch.txt), and what the box ends up with is pinned by
tests/golden/router/. Every delete is preceded by a set of the same thing, so no line can
fail whatever the box has (uci batch's handling of a failed line isn't relied on).

What stays on the box, and why:
- the kill switch's state (wr_block's `enabled`): the wrt helper switches it under its own
  lock, which sync holds while it runs, so router.sh reads it there and sets it after the
  batch; rendered here it could be stale by the time it lands;
- the comparison of the firewall before and after (no change: no commit, no reload) and the
  DNS mark's nftables file, which fw4 includes itself;
- the tunnels (apply_tunnel, drop_tunnel): what the router has now (ifdown of one that's up,
  the tunnel in use) is the box's to see.

wrt's table and DNS mark are router.sh's TABLE and MARK, read from it: one home for each."""

from __future__ import annotations

import os
import re
from typing import List, Tuple

Options = List[Tuple[str, str]]

# Written whole each sync (and then put first): uci keeps them as they were for everything
# but the kill switch's state.
KILL_RULES: Tuple[Tuple[str, Options], ...] = (
    ("wr_block", [("name", "wrt: kill switch, the LAN anywhere but a tunnel"), ("src", "lan"), ("dest", "*"),
                  ("proto", "all"), ("target", "REJECT")]),
    ("wr_tun_ok", [("name", "wrt: the LAN into a tunnel"), ("src", "lan"), ("dest", "wr_tun"), ("proto", "all"),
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
    return (("wr_lan", "rule", lan, ("src",)), ("wr_lan6", "rule6", lan, ("src",)),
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
    # The firewall's first two, so no rule or forwarding of the router's own lets the LAN out
    # ahead of them.
    lines += ["reorder firewall.wr_block=0", "reorder firewall.wr_tun_ok=0"]
    for sec, kind, opts, unwanted in network_rules(table, mark):
        ref = f"network.{sec}"
        lines.append(f"set {ref}={kind}")                       # in place where it is
        lines += [f"set {ref}.{k}={_q(v)}" for k, v in opts]
        for k in unwanted:
            lines += [f"set {ref}.{k}=x", f"delete {ref}.{k}"]
    return "".join(x + "\n" for x in lines)
