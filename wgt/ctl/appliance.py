"""An appliance's README.md in the store (fleet/appliances/<name>/README.md): the person's
notes, and one block at its end that tpk-ctl and wrt-ctl keep: what check found on the
box, when init first set it up, and when each tool's code last went on it, from which
commit. Nothing reads the block to decide anything (its rows are only carried over to the
next one): the tools ask the box each time. The rest of the file is never changed."""

from __future__ import annotations

import os
import subprocess
import time
from typing import Dict, List, Optional

from ..errors import WgtError
from . import home
from .applctl import log

MARK = "<!-- wireguard-tools: from here down is written by wrt-ctl and tpk-ctl at each check -->"
# The block's rows, in order. Code rows are one per role: a box with both can have one old.
ROWS = ("Model", "OS", "Ethernet", "Roles", "Set up", "Router code", "Puck code", "Checked")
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
    elif [ -f /etc/owrt/port-lan ]; then
        echo "PORTS=1: the uplink now (port wan)"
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


def _stamp(now: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(now))


def _rows(text: str) -> Dict[str, str]:
    """The rows a block has now."""
    found = {}
    for line in text.split("\n"):
        cells = line.split("|")
        if len(cells) == 4 and cells[1].strip() in ROWS:
            found[cells[1].strip()] = cells[2].strip()
    return found


def commit(repo: str) -> str:
    """The checkout's commit, short, with "+ edits" when it has uncommitted ones; "" when it
    isn't a git checkout (or there's no git)."""
    def git(*args: str) -> str:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    try:
        head = git("rev-parse", "--short", "HEAD")
        return head + (" + edits" if head and git("status", "--porcelain") else "")
    except OSError:
        return ""


def update_readme(name: str, found: Dict[str, str], by: str, now: Optional[float] = None) -> str:
    """What check found, in the box's README.md block (_write)."""
    return _write(name, {"Model": found.get("MODEL", ""), "OS": found.get("OS", ""),
                         "Ethernet": found.get("PORTS", ""), "Checked": f"{_stamp(now)} by {by}"})


def _noted(name: str, changes: Dict[str, str], once: bool = False) -> None:
    """The rows written; a README that can't be is a warning: the box itself is done."""
    try:
        _write(name, changes, once)
    except (WgtError, OSError, ValueError) as e:       # ValueError: a README that isn't UTF-8
        log(f"WARN: {name}'s README.md wasn't updated: {e}")


def note_setup(name: str, now: Optional[float] = None) -> None:
    """init worked: the day the box was set up, the first time only."""
    _noted(name, {"Set up": _stamp(now)[:10]}, once=True)


def note_code(name: str, role: str, by: str, repo: str, now: Optional[float] = None) -> None:
    """<role>'s ("router", "puck") code is on the box as <repo> has it: when, which commit, by what."""
    _noted(name, {f"{role.capitalize()} code": ", ".join(x for x in (_stamp(now), commit(repo), f"by {by}") if x)})


def forget_code(name: str, role: str) -> None:
    """undo took <role>'s code off the box."""
    _noted(name, {f"{role.capitalize()} code": ""})


def _write(name: str, changes: Dict[str, str], once: bool = False) -> str:
    """The box's README.md with <changes> in its block ("": that row goes; once: a row it has
    stays) and the other rows carried over. Everything above the block's mark, and below its
    end mark, is kept as it is; a new README gets a heading. Returns its path. A README
    that's a symlink isn't replaced (WgtError): it's someone's own arrangement."""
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
    rows = _rows(rest.split(END, 1)[0])
    if not any(changes.values()) and not any(k in rows for k in changes):
        return path                          # nothing to take away
    rows.update({k: v for k, v in changes.items() if not (once and rows.get(k))})
    rows["Roles"] = ", ".join(roles(name))
    block = [MARK, "", "| | |", "|---|---|"]
    block += [f"| {k} | {rows[k].replace('|', '/')} |" for k in ROWS if rows.get(k)]      # a | would end the cell
    if os.path.lexists(path + ".new"):
        os.remove(path + ".new")             # left by a run that stopped: its mode may not be 0600
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(head + "\n".join([*block, "", END]) + "\n" + ("\n" + tail if tail.strip() else ""))
    os.replace(path + ".new", path)
    return path
