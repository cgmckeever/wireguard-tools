"""tpk-ctl's menu (wgt/ctl/menu.py): run with no arguments at a terminal. The puck first (when
there are several), then what to do with it, in plain words; a gateway, when an action is
about one, is picked from the puck's gateways in the store (one: taken without asking)."""

from __future__ import annotations

import os
from typing import Callable, List, Tuple

from ..ctl import home, menu
from ..ctl.applctl import read_settings, tty_line
from .core import PROG, gateways_of, pucks


def _gateways(puck: str) -> Callable[[], List[Tuple[str, str]]]:
    return lambda: [(g, g) for g in gateways_of(puck)]


def _of(*pairs: str) -> Callable[[], List[Tuple[str, str]]]:
    return lambda: [(pairs[i], pairs[i + 1]) for i in range(0, len(pairs), 2)]


def _show_or(word: str, v: str) -> List[str]:
    return [word] + ([v] if v else [])


def sections(puck: str) -> List[menu.Section]:
    A, P = menu.Action, menu.Pick
    p = [puck]
    gw = P("Which gateway?", _gateways(puck), only_one=True)

    def on(g: str) -> List[str]:
        return [f"{puck}.{g}"]
    kinds = _of("", "internet", "--egress --lan", "internet and the friend's LAN",
                "--lan", "the friend's LAN only", "--puck", "the puck's LAN only")
    return [
        ("Everyday — status, tests, device configs, clients on/off", [
            A("Show status", lambda: p + ["status"]),
            A("Watch status live (Ctrl-C to stop)", lambda: p + ["status", "--watch"]),
            A("Run tests (pass/fail)", lambda: p + ["test"]),
            A("Make a config for a device", lambda g, d, k: on(g) + ["client", d] + k.split(),
              [gw, P("Device name, like iphone"), P("What it reaches", kinds)]),
            A("Turn off all clients", lambda: p + ["disable"]),
            A("Turn off one device", lambda d: p + ["disable", d], [P("Device name")]),
            A("Turn clients back on", lambda: p + ["enable"]),
        ]),
        ("Wi-Fi uplink — networks it connects to for internet", [
            A("Edit networks", lambda: p + ["wifi", "edit"]),
            A("Show networks", lambda: p + ["wifi", "list"]),
            A("Push wifi.conf", lambda: p + ["wifi", "sync"]),
        ]),
        ("Gateways — the servers it serves: show, add, remove, redo", [
            A("Show gateways", lambda: p + ["gateway", "list"]),
            A("Add a gateway", lambda g: p + ["gateway", "add", g],
              [P("Server name")]),
            A("Remove a gateway", lambda g: p + ["gateway", "remove", g],
              [P("Which gateway?", _gateways(puck))]),
            A("What a gateway's clients reach", lambda g, m: on(g) + ["mode"] + m.split(),
              [gw, P("Its clients reach", _of("--egress", "internet only",
                                              "--egress --lan", "internet and the friend's LAN", "", "show it"))]),
            A("Redo a gateway's link", lambda g: on(g) + ["link"], [gw]),
            A("Redo a gateway's exit", lambda g: on(g) + ["exit"], [gw]),
            A("Redo everything", lambda: p + ["all"]),
        ]),
        ("Settings — DNS, HTTPS, ethernet port, LAN address, hotspot", [
            A("Show settings", lambda: p + ["config"]),
            A("Puck DNS on or off", lambda v: p + _show_or("dns", v),
              [P("Puck DNS", _of("on", "on (the puck answers DNS)", "off", "off", "", "show it"))]),
            A("HTTPS on or off (OpenWrt)", lambda v: p + _show_or("https", v),
              [P("HTTPS", _of("on", "on", "off", "off (plain HTTP, faster)", "", "show it"))]),
            A("Ethernet port: LAN or uplink (OpenWrt)", lambda v: p + _show_or("port", v),
              [P("Ethernet port", _of("lan", "LAN", "wan", "uplink (drops a connection over that cable)",
                                       "", "show it"))]),
            A("Show LAN address (OpenWrt)", lambda: p + ["lan"]),
            A("Change LAN address (OpenWrt)", lambda a: p + ["lan", a],
              [P("New address, like 192.168.8.1/24")]),
            A("Show hotspot Wi-Fi (OpenWrt)", lambda: p + ["ap"]),
            A("Push ap.conf (OpenWrt)", lambda: p + ["ap", "sync"]),
        ]),
        ("Maintenance — check, shell, reboot, power off", [
            A("Check (changes nothing)", lambda: p + ["check"]),
            A("Open a shell (exit to come back)", lambda: p + ["ssh"]),
            A("Reboot", lambda: p + ["reboot"],
              confirm=f"Reboot {puck}? Everything through it drops for a minute or two."),
            A("Power off (safe to unplug after)", lambda: p + ["shutdown"]),
        ]),
        ("Set up, take down — set up, remove, ssh config, add a puck", [
            A("Set up this puck", lambda: p + ["init"]),
            A("Update its tunnel-puck scripts", lambda: p + ["update"]),
            A("Remove tunnel-puck from it (settings stay)", lambda: p + ["undo"],
              confirm=f"Remove tunnel-puck from {puck}? Its links and jumps stop until it's set up again."),
            A("Remove tunnel-puck and cloudflared", lambda: p + ["undo", "all"],
              confirm=f"Remove tunnel-puck and cloudflared from {puck}? Its links, jumps and emergency door stop."),
            A("Show its ssh config entry", lambda: p + ["ssh-config"]),
            A("Add all pucks to your ssh config", lambda: ["ssh-config", "install"]),
            A("Add another puck", lambda n: ["new", n],     # new asks about a Wi-Fi list itself
              [P("The new puck's name (a-z, 0-9 and -; over 10 characters, it asks for a short one)")]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    names = pucks()
    if not names:
        menu.out(f"no pucks yet: {PROG} new <puck> makes one")
        return 0
    chosen = [names[0]]

    def pick_puck(leave: Tuple[str, str] = ("b", "back")) -> bool:
        now = pucks()     # afresh: an action may have added one ("Add another puck")
        k = menu.choose(tty_line, "Which puck?", [(str(i), n) for i, n in enumerate(now, 1)] + [leave])
        if k == leave[0]:
            return False
        chosen[0] = now[int(k) - 1]
        return True

    if len(names) > 1 and not pick_puck(("q", "quit")):
        return 0

    def title() -> str:
        conf = os.path.join(home.puck_dir(chosen[0]), "puck.conf")
        ssh = read_settings(conf).get("SSH_LAN", "") if os.path.exists(conf) else ""
        gws = ", ".join(gateways_of(chosen[0])) or "none yet"
        return f"{PROG}: {chosen[0]}" + (f" ({ssh})" if ssh else "") + f", serving: {gws}"

    letters = [("p", "another puck", pick_puck)]   # always: one added from here can then be picked
    return menu.run(title, lambda: sections(chosen[0]), main, PROG, tty_line, letters)
