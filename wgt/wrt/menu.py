"""wrt-ctl's menu (wgt/ctl/menu.py): run with no arguments at a terminal. The router first
(when there are several), then what to do with it, in plain words; the choices an action
needs come from the store (the device's configs, the server list); Switch tunnel is `use`
with no tunnel, which asks from the router's own list (its names can differ from the store's)."""

from __future__ import annotations

import os
from typing import Callable, List, Tuple

from .. import store as wgt_store
from ..ctl import home, menu, remote
from ..ctl.applctl import read_settings, tty_line
from .core import PROG, device_configs, routers, store


def _configs(name: str) -> Callable[[], List[Tuple[str, str]]]:
    """The device's configs from wireguard-tools, as "<server> <config>" (its file is
    <server>.<config>.conf). Not the sweep's warp.<device>.conf or a file put there by hand:
    remove asks wgt-ctl about the server, which they don't come from."""
    def found() -> List[Tuple[str, str]]:
        out = []
        for f in device_configs(name):
            if "# wireguard-tools client: " not in (wgt_store.read_text(f) or ""):
                continue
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
        ("Everyday — status, switch tunnel, kill switch", [
            A("Show status", lambda: r + ["status"]),
            A("Watch status live (Ctrl-C to stop)", lambda: r + ["status", "--watch"]),
            A("Switch tunnel", lambda: r + ["use"]),
            A("Kill switch on or off", lambda v: r + ["killswitch"] + ([v] if v else []),
              [P("Kill switch", _of("on", "on (internet only through a tunnel)", "off", "off", "", "show it"))]),
        ]),
        ("Wi-Fi uplink — networks it connects to for internet", [
            A("Edit networks", lambda: r + ["wifi", "edit"]),
            A("Show networks", lambda: r + ["wifi", "list"]),
            A("Push wifi.conf", lambda: r + ["wifi", "sync"]),
        ]),
        ("Wi-Fi hotspot — the network your devices join", [
            A("Show hotspots", lambda: r + ["ap", "list"]),
            A("Push ap.conf", lambda: r + ["ap", "sync"]),
            A("Switch hotspot", lambda n: r + ["ap", "use", n],
              [P("Hotspot name, as in ap.conf")]),
        ]),
        ("Tunnels — show, add, remove, sync", [
            A("Show tunnels", lambda: r + ["config"]),
            A("Add a tunnel", lambda s: r + ["add", s],
              [P("Which server?", _servers)]),
            A("Remove a tunnel", lambda c: r + ["remove"] + c.split(" ", 1),
              [P("Which config?", _configs(name))]),
            A("Sync tunnels from wg-tunnels", lambda: r + ["sync"]),
        ]),
        ("Settings — router.conf, HTTPS, ethernet port, LAN address", [
            A("Apply router.conf", lambda: r + ["settings"]),
            A("HTTPS on or off", lambda v: r + ["https"] + ([v] if v else []),
              [P("HTTPS", _of("on", "on", "off", "off (plain HTTP, faster)", "", "show it"))]),
            A("Ethernet port: LAN or uplink", lambda v: r + ["port"] + ([v] if v else []),
              [P("Ethernet port", _of("lan", "LAN", "wan", "uplink (drops a connection over that cable)",
                                       "", "show it"))]),
            A("Show LAN address", lambda: r + ["lan"]),
            A("Change LAN address", lambda a: r + ["lan", a],
              [P("New address, like 192.168.8.1/24")]),
        ]),
        ("Maintenance — check, log, shell, reboot", [
            A("Check (changes nothing)", lambda: r + ["check"]),
            A("Fetch log", lambda: r + ["log"]),
            A("Follow log live (Ctrl-C to stop)", lambda: r + ["log", "tail"]),
            A("Open a shell (exit to come back)", lambda: r + ["ssh"]),
            A("Reboot", lambda: r + ["reboot"], confirm=f"Reboot {name}? Its LAN drops for a minute or two."),
        ]),
        ("Set up, take down — set up, remove, add a router", [
            A("Set up this router", lambda: r + ["init"]),
            A("Remove wrt from this router (settings stay)", lambda: r + ["undo"]),
            A("Add another router", lambda n, a, w: ["new", n, a] + w.split(),
              [P("Name, like travel-1"),
               P("LAN address, like 192.168.8.1"),
               P("Make a wifi.conf for it too?", _of("--wifi", "yes", "", "no"))]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    names = routers()
    if not names:
        menu.out(f"no routers yet: {PROG} new <router> <address> makes one (then check, init, sync)")
        return 0
    chosen = [names[0]]

    def pick_router(leave: Tuple[str, str] = ("b", "back")) -> bool:
        now = routers()     # afresh: an action may have added one ("Add another router")
        k = menu.choose(tty_line, "Which router?", [(str(i), n) for i, n in enumerate(now, 1)] + [leave])
        if k == leave[0]:
            return False
        chosen[0] = now[int(k) - 1]
        return True

    if len(names) > 1 and not pick_router(("q", "quit")):
        return 0

    def title() -> str:
        conf = os.path.join(store(home.router_dir, chosen[0]), "router.conf")
        ssh = read_settings(conf).get("SSH", "") if os.path.exists(conf) else ""
        return f"{PROG}: {chosen[0]}" + (f" ({ssh})" if ssh else "")

    letters = [("r", "another router", pick_router)]   # always: one added from here can then be picked
    return menu.run(title, lambda: sections(chosen[0]), main, PROG, tty_line, letters)
