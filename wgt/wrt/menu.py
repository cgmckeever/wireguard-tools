"""wrt-ctl's menu (wgt/ctl/menu.py): run with no arguments at a terminal. The router first
(when there are several), then what to do with it, in plain words; the choices an action
needs come from the store (the device's configs, the server list), never from the router."""

from __future__ import annotations

import os
from typing import Callable, List, Tuple

from ..ctl import home, menu, remote
from ..ctl.applctl import read_settings, tty_line
from .core import PROG, device_configs, routers, store, tunnel_names


def _tunnels(name: str) -> Callable[[], List[Tuple[str, str]]]:
    def found() -> List[Tuple[str, str]]:
        return [(t, f"{t}  ({os.path.basename(f)})") for t, f in tunnel_names(device_configs(name), name)] + [
            ("none", "none: no tunnel (the kill switch decides whether the LAN gets out)")]
    return found


def _configs(name: str) -> Callable[[], List[Tuple[str, str]]]:
    """The device's configs, as "<server> <config>" (its file is <server>.<config>.conf)."""
    def found() -> List[Tuple[str, str]]:
        out = []
        for f in device_configs(name):
            server, _, config = os.path.basename(f)[:-len(".conf")].partition(".")
            out.append((f"{server} {config}", f"{config}  on {server}"))
        return out
    return found


def _servers() -> List[Tuple[str, str]]:
    return [(s.name, f"{s.name}  ({s.target})") for s in remote.servers()]


def _of(*pairs: str) -> Callable[[], List[Tuple[str, str]]]:
    return lambda: [(pairs[i], pairs[i + 1]) for i in range(0, len(pairs), 2)]


def sections(name: str) -> List[menu.Section]:
    A, P = menu.Action, menu.Pick
    r = [name]
    return [
        ("Everyday — status, use a tunnel, kill switch", [
            A("Status: the tunnels, the one in use, the kill switch, the uplink", lambda: r + ["status"]),
            A("Watch the status live (Ctrl-C stops)", lambda: r + ["status", "--watch"]),
            A("Use a tunnel (the LAN goes out through it)", lambda t: r + ["use", t],
              [P("Which tunnel?", _tunnels(name))]),
            A("Kill switch", lambda v: r + ["killswitch"] + ([v] if v else []),
              [P("Kill switch:", _of("on", "on: the LAN only gets out through a tunnel",
                                     "off", "off: the LAN gets out without one too",
                                     "", "show which it is"))]),
        ]),
        ("Wi-Fi it joins — the networks it uses for internet", [
            A("Edit the list: add, enable, disable, delete, then push to the router", lambda: r + ["wifi", "edit"]),
            A("Show its saved networks and the uplink now", lambda: r + ["wifi", "list"]),
            A("Push wifi.conf to the router as it is", lambda: r + ["wifi", "sync"]),
        ]),
        ("Wi-Fi it broadcasts — its own network, for your devices", [
            A("Show its access points", lambda: r + ["ap", "list"]),
            A("Push ap.conf to the router", lambda: r + ["ap", "sync"]),
            A("Switch to another of its access points", lambda n: r + ["ap", "use", n],
              [P("The access point's name (as ap.conf has it)")]),
        ]),
        ("Tunnels — add, remove, show its WireGuard tunnels", [
            A("Show its tunnels: which of the device's configs makes each", lambda: r + ["config"]),
            A("Add a tunnel: a new config for it on a server", lambda s: r + ["add", s],
              [P("On which server?", _servers)]),
            A("Remove a tunnel: its config on the server", lambda c: r + ["remove"] + c.split(" ", 1),
              [P("Which config?", _configs(name))]),
            A("Sync: the router's tunnels become the device's configs", lambda: r + ["sync"]),
        ]),
        ("The router — check, log, settings, HTTPS, port, LAN, shell, reboot", [
            A("Check it (reads only): what's there, what would clash", lambda: r + ["check"]),
            A("Fetch its log into wg-tunnels", lambda: r + ["log"]),
            A("Follow its log live (Ctrl-C stops)", lambda: r + ["log", "tail"]),
            A("Apply router.conf's settings (web page, scanning, watchdog, log)", lambda: r + ["settings"]),
            A("Web page over HTTPS", lambda v: r + ["https"] + ([v] if v else []),
              [P("HTTPS:", _of("off", "off: plain HTTP only (quicker on a small box)",
                               "on", "on: HTTPS, plain HTTP sent there", "", "show which it is"))]),
            A("Ethernet port", lambda v: r + ["port"] + ([v] if v else []),
              [P("The ethernet port:", _of("", "show what it is", "lan", "the LAN",
                                           "wan", "the uplink (a session over that cable ends)"))]),
            A("Show its LAN address", lambda: r + ["lan"]),
            A("Change its LAN address (asks first)", lambda a: r + ["lan", a],
              [P("The new address and size, like 192.168.8.1/24")]),
            A("A shell on it (exit to come back)", lambda: r + ["ssh"]),
            A("Reboot it", lambda: r + ["reboot"], confirm=f"Reboot {name}? Its LAN drops for a minute or two."),
        ]),
        ("Set up, take down — first setup, undo, add another router", [
            A("Set it up: hostname, packages, router.conf's settings", lambda: r + ["init"]),
            A("Take wrt off it (tunnels, kill switch, page; the settings stay)", lambda: r + ["undo"]),
            A("Add another router: a settings file to fill in", lambda n, a, w: ["new", n, a] + w.split(),
              [P("The new router's name (its device name, like travel-1)"),
               P("Its LAN address, like 192.168.8.1"),
               P("A Wi-Fi list for it too?", _of("--wifi", "yes: a wifi.conf to fill in", "", "no"))]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    names = routers()
    if not names:
        menu.out(f"no routers yet: {PROG} new <router> <address> makes one (then check, init, sync)")
        return 0
    chosen = [names[0]]

    def pick_router(leave: Tuple[str, str] = ("b", "back")) -> bool:
        k = menu.choose(tty_line, "Which router?", [(str(i), n) for i, n in enumerate(names, 1)] + [leave])
        if k == leave[0]:
            return False
        chosen[0] = names[int(k) - 1]
        return True

    if len(names) > 1 and not pick_router(("q", "quit")):
        return 0

    def title() -> str:
        conf = os.path.join(store(home.router_dir, chosen[0]), "router.conf")
        ssh = read_settings(conf).get("SSH", "") if os.path.exists(conf) else ""
        return f"{PROG}: {chosen[0]}" + (f" ({ssh})" if ssh else "")

    letters = [("r", "another router", pick_router)] if len(names) > 1 else []
    return menu.run(title, lambda: sections(chosen[0]), main, PROG, tty_line, letters)
