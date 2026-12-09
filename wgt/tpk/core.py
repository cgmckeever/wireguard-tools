"""tpk-ctl's ground floor: its commands and settings' names, the store's paths for a puck,
ids.sh's names and numbers, and the jump codes; the pieces it shares with wrt-ctl
(messages, settings files, Wi-Fi lists) are wgt/ctl/applctl.py's, imported here.
Everything here runs on this computer; reach.py is how it gets to the puck and gateways.

A puck's settings are fleet/appliances/<puck>/puck/puck.conf in the store (wgt/ctl/home.py),
plus one gateways/<gateway>.conf per gateway it serves and an optional wifi.conf.
They're NAME="value" lines (shell syntax, so they read the same on the puck
side's scripts), read strictly: a comment, a blank line or one assignment per
line, with $HOME the only thing expanded."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Dict, List

from ..ctl import home
from ..ctl.applctl import (  # noqa: F401 (the shared pieces, here for tpk-ctl's own modules)
    BANDS,
    EXAMPLE_LINES,
    OPEN_FLAG,
    Stop,
    ago,
    ask_yes,
    die,
    dry_run,
    have_tty,
    log,
    network_problem,
    out,
    private_dir,
    prog,
    q,
    read_list,
    read_settings,
    result,
    save_setting,
    set_prog,
    shown,
    size,
    tty_line,
    valid_psk,
    wifi_list_or_stop,
    wifi_password,
    words,
    write_private,
)
from ..errors import WgtError

PROG = "tpk-ctl"
COMMANDS = [
    "new", "config", "ssh-config", "init", "gateway", "link", "exit", "client", "mode", "disable", "enable",
    "status", "wifi", "ap", "https", "dns", "test", "ssh", "reboot", "shutdown", "all", "undo", "check", "port", "lan",
]
GATEWAY_VARS = [
    "TPK_ROUTING", "PUCK_PORT", "TPK_LINK", "GATEWAY_SSH", "GATEWAY_HOST", "CLIENT_IPS", "CLIENT_IP6S",
    "WG_IF", "WG_SUBNET", "WGT_SERVER", "JUMP_CODE", "JUMP_LABEL", "JUMP_LAN", "JUMP_LAN_CODE",
    "JUMP_LAN_LABEL", "JUMP_LANONLY", "JUMP_LANONLY_CODE", "JUMP_LANONLY_LABEL", "JUMP_PUCKLAN",
    "JUMP_PUCKLAN_CODE", "JUMP_PUCKLAN_LABEL", "JUMP_PUCKLAN_MAP", "TPK_DISABLED",
    "TPK_DISABLED_CONFIGS",
]
# What ids.sh's link_ids sets (the link's names and numbers).
ID_VARS = [
    "LINK_IF", "KILL_NAME", "LINK_NET", "GATEWAY_LINK", "PUCK_LINK", "JUMP_NET", "TABLE", "PRIO_ROUTE",
    "PRIO_KILL", "LINK_N", "PK_IF", "RTUN_IF", "RTUN_LAN_IF", "RTUN_LO_IF", "RTUN_PORT", "RTUN_LAN_PORT",
    "RTUN_LO_PORT", "LAN_MAP", "RTUN_PL_IF", "RTUN_PL_PORT", "PUCK_MAP",
]


def lan_as(lan: str, lan_map: str) -> str:
    """How a puck's LAN is reached through its LAN jumps: 192.168.1.0/24 and 10.100.0.0/24 ->
    "192.168.1.x as 10.100.0.x" (the /24 the puck is in, mapped one to one)."""
    if not lan or not lan_map or "/" not in lan:
        return ""
    net, bits = lan.split("/", 1)
    to = lan_map.split("/")[0].rsplit(".", 1)[0]
    if not bits.isdigit() or int(bits) < 24:
        return f"the /24 of it the puck is in, as {to}.x"      # a bigger LAN: only that /24 is mapped
    return f"{net.rsplit('.', 1)[0]}.x as {to}.x"


def placeholder(value: str) -> bool:
    return value == "" or "example.com" in value or "<" in value


def is_command(word: str) -> bool:
    return word in COMMANDS


# --- the store ---

def _store(fn, *args) -> str:
    try:
        return fn(*args)
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None


def puck_file(puck: str) -> str:
    return os.path.join(_store(home.puck_dir, puck), "puck.conf")


def wifi_file(puck: str) -> str:
    """The box's Wi-Fi list (fleet/appliances/<puck>/wifi.conf), the same one wrt-ctl reads."""
    return _store(home.appliance_wifi, puck)


def gateway_file(puck: str, gw: str) -> str:
    return os.path.join(_store(home.puck_dir, puck), "gateways", f"{gw}.conf")


def pucks() -> List[str]:
    """The configured pucks: appliances with a puck/puck.conf, in the shell's glob order."""
    try:
        names = home.with_role("puck")
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None
    return sorted(names, key=_glob_key)


def gateways_of(puck: str) -> List[str]:
    d = os.path.join(_store(home.puck_dir, puck), "gateways")
    return sorted((n[:-5] for n in _listing(d) if n.endswith(".conf")), key=_glob_key)


def _listing(d: str) -> List[str]:
    try:
        return [n for n in os.listdir(d) if not n.startswith(".")]
    except OSError:
        return []


def _glob_key(name: str) -> bytes:
    return name.encode()       # sh's glob order with LC_ALL=C; names are a-z, 0-9 and - anyway


# --- ids.sh: the link's names and numbers (its one home, shared with the puck and gateway scripts) ---

class Ids:
    """Runs ids.sh's functions with sh, so tpk-ctl, puck.sh and `wgt gateway` agree."""

    def __init__(self, here: str):
        self.ids = os.path.join(here, "ids.sh")

    def _sh(self, body: str, **env: str) -> subprocess.CompletedProcess:
        e = dict(os.environ, **env)
        return subprocess.run(["sh", "-c", f'. "$0"; {body}', self.ids], env=e, capture_output=True, text=True)

    def _check(self, r: subprocess.CompletedProcess) -> None:
        if r.returncode:
            raise Stop(r.returncode, r.stderr.rstrip("\n"))

    def link_ids(self, puck: str, link: str, gateway: str = "", puck_map: str = "") -> Dict[str, str]:
        show = "; ".join(f'printf "%s=%s\\n" {v} "${v}"' for v in ID_VARS)
        r = self._sh(f"link_ids && {{ {show}; }}", PUCK_NAME=puck, TPK_LINK=link, GATEWAY_NAME=gateway,
                     JUMP_PUCKLAN_MAP=puck_map)
        self._check(r)
        return dict(line.split("=", 1) for line in r.stdout.splitlines())

    def name_ok(self, kind: str, name: str) -> None:
        self._check(self._sh('name_ok "$K" "$N"', K=kind, N=name))

    def gateway_name_ok(self, name: str) -> None:
        self._check(self._sh('gateway_name_ok "$N"', N=name))

    def puck_name_ok(self, name: str) -> None:
        self.link_ids(name, "")


def stop_text(e: WgtError) -> Stop:
    return Stop(1, f"{PROG}: {e}")


def choose(what: str, names: List[str], default: str, hint: str) -> str:
    """One of <names>: the only one; with several a numbered list (<default> on
    Enter), or <default> itself with no terminal, else stop with <hint>."""
    if default and default not in names:
        die(f"the default {what} '{default}' isn't one of: {words(names)}")
    if len(names) == 1:
        return names[0]
    if not have_tty():
        if not default:
            die(f"{hint} (one of: {words(names)})")
        return default
    print(f"Which {what}?", file=sys.stderr)
    for i, n in enumerate(names, 1):
        print(f"  {i}) {n}" + ("  (default)" if n == default else ""), file=sys.stderr)
    answer = tty_line(f"[number or name{', Enter for ' + default if default else ''}]: ") or default
    if not answer:
        die(f"no {what} chosen")
    number = re.fullmatch(r"[0-9]+", answer) is not None
    pick = names[int(answer) - 1] if number and 0 < int(answer) <= len(names) else ("" if number else answer)
    if pick not in names:
        die(f"no {what} '{answer}' (one of: {words(names)})")
    return pick


def shorten(text: str, n: int) -> str:
    return text[:n].rstrip("-")


def short_name(box: str) -> str:
    """The puck's name on its links (wgpk_<name> on each gateway, its jump codes unless a
    gateway file sets them): puck.conf's PUCK_NAME, else the box's own name."""
    return read_settings(puck_file(box)).get("PUCK_NAME", "") or box


def short_default(box: str) -> str:
    """What PUCK_NAME is offered as for a box whose name won't do: its first 10 characters
    (ids.sh's limit for a puck's name)."""
    return shorten(box, 10)


def jump_code(code: str, puck: str) -> str:
    return code or shorten(puck, 6)


def lan_code(code: str, on: str, jump: str, letter: str) -> str:
    if code:
        return code
    return f"{shorten(jump, 4)}-{letter}" if on == "yes" else ""


def server_of(routing: str, wgt_server: str, ssh: str) -> str:
    return f"wgt:{wgt_server}" if routing == "wgt" else f"ssh:{ssh}"
