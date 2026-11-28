"""An appliance's README.md in the store (fleet/appliances/<name>/README.md): the person's
notes, and one block at its end that tpk-ctl check and wrt-ctl check keep, saying what
they found on the box. Nothing reads the block to decide anything: the tools ask the
box each time. The rest of the file is never changed."""

from __future__ import annotations

import os
import time
from typing import Dict, List, Optional

from ..errors import WgtError
from . import home

MARK = "<!-- wireguard-tools: from here down is written by wrt-ctl and tpk-ctl at each check -->"
END = "<!-- wireguard-tools: end of the block (notes below it are kept too) -->"

# What the box is, asked over ssh as `sh -s` on stdin (reads only; root not needed):
# KEY=value lines.
PROBE = r"""
m=$( { cat /tmp/sysinfo/model || tr -d '\000' < /proc/device-tree/model; } 2>/dev/null || echo unknown)
echo "MODEL=$m"
if [ -f /etc/openwrt_release ]; then
    . /etc/openwrt_release
    echo "OS=$DISTRIB_DESCRIPTION ($DISTRIB_TARGET)"
    d=$(uci -q get network.wan.device || uci -q get network.wan.ifname)    # ifname before 21.02
    if [ -n "$d" ] && [ -e "/sys/class/net/$d" ]; then
        if [ "$(uci -q get network.wan.disabled)" = 1 ] && uci -q show network | grep -q "\.ports=.*'$d'"; then
            echo "PORTS=2: the wan port ($d) is a LAN port now"
        else
            echo "PORTS=2: one LAN, and the wan port ($d) for a wired uplink"
        fi
    elif [ -f /etc/tunnel-puck/port-lan ]; then
        echo "PORTS=1: the uplink now (tunnel-puck's port step)"
    else
        echo "PORTS=1: the LAN"
    fi
else
    echo "OS=$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
fi
"""


def parse(text: str) -> Dict[str, str]:
    found = {}
    for line in text.split("\n"):
        key, sep, value = line.partition("=")
        if sep and key in ("MODEL", "OS", "PORTS"):
            found[key] = value.strip()
    return found


def roles(name: str) -> List[str]:
    """The box's roles, from the store, with the command for each."""
    out = []
    if os.path.exists(os.path.join(home.puck_dir(name), "puck.conf")):
        gws = sorted(n[:-5] for n in _listing(os.path.join(home.puck_dir(name), "gateways")) if n.endswith(".conf"))
        out.append(f"puck (`tpk-ctl {name}`" + (f"; gateways: {', '.join(gws)}" if gws else "") + ")")
    if os.path.exists(os.path.join(home.router_dir(name), "router.conf")):
        out.append(f"router (`wrt-ctl {name}`)")
    return out


def _listing(d: str) -> List[str]:
    try:
        return [n for n in os.listdir(d) if not n.startswith(".")]
    except OSError:
        return []


def block(name: str, found: Dict[str, str], by: str, now: Optional[float] = None) -> str:
    rows = [("Model", found.get("MODEL", "")), ("OS", found.get("OS", "")), ("Ethernet", found.get("PORTS", "")),
            ("Roles", ", ".join(roles(name))),
            ("Checked", time.strftime("%Y-%m-%d %H:%M", time.localtime(now)) + f" by {by}")]
    lines = [MARK, "", "| | |", "|---|---|"]
    lines += [f"| {k} | {v.replace('|', '/')} |" for k, v in rows if v]      # a | would end the cell
    return "\n".join(lines + ["", END]) + "\n"


def update_readme(name: str, found: Dict[str, str], by: str, now: Optional[float] = None) -> str:
    """The box's README.md with a fresh block: everything above its mark, and below its end
    mark, kept as it is; a new README gets a heading. Returns its path. A README that's a
    symlink isn't replaced (WgtError): it's someone's own arrangement."""
    path = os.path.join(home.appliance_dir(name), "README.md")
    if os.path.islink(path):
        raise WgtError(f"{path} is a symlink: its block isn't updated (it isn't replaced)")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = f"# {name}\n\nYour notes about this box go here; the tools only change the block below.\n"
    head, _, rest = text.partition(MARK)
    head = head.rstrip("\n") + "\n\n"
    # Notes below the block are kept; a block from before END was everything after the mark.
    tail = rest.split(END, 1)[1].lstrip("\n") if END in rest else ""
    if os.path.lexists(path + ".new"):
        os.remove(path + ".new")             # left by a run that stopped: its mode may not be 0600
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(head + block(name, found, by, now) + ("\n" + tail if tail.strip() else ""))
    os.replace(path + ".new", path)
    return path
