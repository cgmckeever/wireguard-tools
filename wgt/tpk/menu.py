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
    kinds = _of("", "the internet, through the puck",
                "--egress --lan", "the internet and the friend's LAN",
                "--lan", "the friend's LAN only",
                "--puck", "the puck's own LAN only (a router's)")
    return [
        ("Everyday — status, test, configs for devices, turn clients off/on", [
            A("Status: the puck, each gateway's link, jumps and clients", lambda: p + ["status"]),
            A("Watch the status live (Ctrl-C stops)", lambda: p + ["status", "--watch"]),
            A("Test: PASS/FAIL for the puck and each gateway", lambda: p + ["test"]),
            A("A config for a device through the puck", lambda g, d, k: on(g) + ["client", d] + k.split(),
              [gw, P("The device's name (like iphone)"), P("What it reaches:", kinds)]),
            A("Turn off every client through the puck (links and configs stay)", lambda: p + ["disable"]),
            A("Turn one device's clients off", lambda d: p + ["disable", d], [P("The device's name")]),
            A("Let back in what was turned off", lambda: p + ["enable"]),
        ]),
        ("Wi-Fi it joins — the networks it uses for internet", [
            A("Edit the list: add, enable, disable, delete, then push to the puck", lambda: p + ["wifi", "edit"]),
            A("Show its saved networks and the uplink now", lambda: p + ["wifi", "list"]),
            A("Push wifi.conf to the puck as it is", lambda: p + ["wifi", "sync"]),
        ]),
        ("Gateways — the servers it serves: add, remove, redo", [
            A("Show the gateways: routing, link, interfaces, jumps", lambda: p + ["gateway", "list"]),
            A("Serve a new gateway (its settings, link, exit, test)", lambda g: p + ["gateway", "add", g],
              [P("The gateway's server name")]),
            A("Stop serving a gateway (its configs, jumps, link, settings)", lambda g: p + ["gateway", "remove", g],
              [P("Which gateway?", _gateways(puck))]),
            A("Show or change what a gateway's clients reach", lambda g, m: on(g) + ["mode"] + m.split(),
              [gw, P("Mode:", _of("", "show it", "--egress", "the internet only",
                                  "--egress --lan", "the internet and the friend's LAN"))]),
            A("Redo a gateway's link (keys exchanged for you)", lambda g: on(g) + ["link"], [gw]),
            A("Redo a gateway's exit (DNS, or the jumps)", lambda g: on(g) + ["exit"], [gw]),
            A("Redo everything: each gateway's link and exit, Wi-Fi, test", lambda: p + ["all"]),
        ]),
        ("The puck — settings, check, DNS, HTTPS, port, LAN, shell, reboot", [
            A("Show the settings, the puck's and each gateway's", lambda: p + ["config"]),
            A("Check it (reads only): what's there, what would clash", lambda: p + ["check"]),
            A("Puck DNS for the jumps' devices", lambda v: p + _show_or("dns", v),
              [P("Puck DNS:", _of("on", "on: the puck answers their DNS", "off", "off: their own",
                                  "", "show which it is"))]),
            A("Web page over HTTPS (OpenWrt)", lambda v: p + _show_or("https", v),
              [P("HTTPS:", _of("off", "off: plain HTTP only (quicker on a small box)",
                               "on", "on: HTTPS, plain HTTP sent there", "", "show which it is"))]),
            A("Ethernet port (OpenWrt)", lambda v: p + _show_or("port", v),
              [P("The ethernet port:", _of("", "show what it is", "lan", "the LAN",
                                           "wan", "the uplink (a session over that cable ends)"))]),
            A("Show its LAN address (OpenWrt)", lambda: p + ["lan"]),
            A("Change its LAN address (OpenWrt; asks first)", lambda a: p + ["lan", a],
              [P("The new address and size, like 192.168.8.1/24")]),
            A("Show the Wi-Fi it broadcasts (OpenWrt)", lambda: p + ["ap"]),
            A("Push ap.conf to it (OpenWrt)", lambda: p + ["ap", "sync"]),
            A("A shell on it (exit to come back)", lambda: p + ["ssh"]),
            A("Reboot it, and wait until it answers", lambda: p + ["reboot"],
              confirm=f"Reboot {puck}? Everything through it drops for a minute or two."),
            A("Power it off, safe to unplug", lambda: p + ["shutdown"]),
        ]),
        ("Set up, take down — first setup, undo, ssh config, add another puck", [
            A("Set it up: packages, updates, watchdog", lambda: p + ["init"]),
            A("Take it off every gateway and the puck (the settings stay)", lambda: p + ["undo"]),
            A("... and cloudflared too", lambda: p + ["undo", "all"]),
            A("Show its ~/.ssh/config entry (for SSH_CLOUDFLARE)", lambda: p + ["ssh-config"]),
            A("Add every puck's entry to your ssh config", lambda: ["ssh-config", "install"]),
            A("Add another puck: a settings file to fill in", lambda n, w: ["new", n] + w.split(),
              [P("The new puck's name (a-z, 0-9 and -; over 10 characters, it asks for a short one)"),
               P("A Wi-Fi list for it too?", _of("--wifi", "yes: a wifi.conf to fill in", "", "no"))]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    names = pucks()
    if not names:
        menu.out(f"no pucks yet: {PROG} new <puck> makes one")
        return 0
    chosen = [names[0]]

    def pick_puck(leave: Tuple[str, str] = ("b", "back")) -> bool:
        k = menu.choose(tty_line, "Which puck?", [(str(i), n) for i, n in enumerate(names, 1)] + [leave])
        if k == leave[0]:
            return False
        chosen[0] = names[int(k) - 1]
        return True

    if len(names) > 1 and not pick_puck(("q", "quit")):
        return 0

    def title() -> str:
        conf = os.path.join(home.puck_dir(chosen[0]), "puck.conf")
        ssh = read_settings(conf).get("SSH_LAN", "") if os.path.exists(conf) else ""
        gws = ", ".join(gateways_of(chosen[0])) or "none yet"
        return f"{PROG}: {chosen[0]}" + (f" ({ssh})" if ssh else "") + f", serving: {gws}"

    letters = [("p", "another puck", pick_puck)] if len(names) > 1 else []
    return menu.run(title, lambda: sections(chosen[0]), main, PROG, tty_line, letters)
