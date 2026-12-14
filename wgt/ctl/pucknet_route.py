"""pucknet-route: this computer's route to pucknet (10.102.0.0/16) through one of its links.

Needed only when this computer's internet comes from somewhere other than the box it's on
(a hotel's Wi-Fi, and a cable to a box): 10.102.x would follow the internet instead. It
lists the links with a router, naming the ones that are your boxes (by router.conf's SSH
and puck.conf's SSH_LAN), and adds the route through the one picked: for now (gone at
reboot), or kept (macOS: the network service's own routes, applied whenever that adapter
is up). It never touches a box. Each command it runs as root is shown first, then run
through sudo, which asks for the password itself."""

from __future__ import annotations

import ipaddress
import os
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from ..const import PUCKNET_NET
from . import home, menu
from .applctl import Stop, die, have_tty, log, out, read_settings, set_prog, tty_line

PROG = "pucknet-route"
NET = ipaddress.ip_network(PUCKNET_NET)
DEST, MASK = str(NET.network_address), str(NET.netmask)
PROBE = str(NET.network_address + 1)           # an address inside it, for "where does it go"
USAGE = f"""usage: {PROG} [add <device|box> [now|keep] | status | remove]
  (none)          pick a link from a numbered list, then for now or kept (a terminal)
  add <device|box> [now|keep]   the same without the list: by device (en8) or box name
  status          where {PUCKNET_NET} goes now, and the routes kept
  remove          take both away (the one for now, and every kept one)"""

Run = Callable[[List[str]], Tuple[int, str]]
Sudo = Callable[[List[str]], int]


def run_capture(argv: List[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return 127, ""
    return r.returncode, r.stdout


def run_sudo(argv: List[str]) -> int:
    """The command as root, shown first; sudo asks for the password at the terminal."""
    cmd = ["sudo", *argv] if os.geteuid() != 0 else argv
    out(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd).returncode


@dataclass
class Link:
    service: str        # macOS's network service ("USB 10/100/1000 LAN"); the device on Linux
    device: str
    router: str
    box: str = ""       # your box at that router, by name
    internet: bool = False


def boxes() -> Dict[str, str]:
    """The address each of your boxes is reached at on its LAN -> its name."""
    found: Dict[str, str] = {}
    for role, conf, key in (("router", "router.conf", "SSH"), ("puck", "puck.conf", "SSH_LAN")):
        for name in home.with_role(role):
            folder = home.router_dir(name) if role == "router" else home.puck_dir(name)
            host = read_settings(os.path.join(folder, conf)).get(key, "").rsplit("@", 1)[-1]
            if host:
                found.setdefault(host, name)
    return found


def is_mac(run: Run) -> bool:
    return platform.system() == "Darwin" if run is run_capture else run(["uname"])[1].strip() == "Darwin"


def mac_links(run: Run) -> List[Link]:
    _, text = run(["networksetup", "-listnetworkserviceorder"])
    _, dflt = run(["route", "-n", "get", "default"])
    m = re.search(r"interface: (\S+)", dflt)
    internet = m.group(1) if m else ""
    found = []
    for service, device in re.findall(r"^\(\d+\) (.+)\n\(Hardware Port: [^,]*, Device: (\w+)\)", text, re.M):
        rc, router = run(["ipconfig", "getoption", device, "router"])
        if rc == 0 and router.strip():
            found.append(Link(service, device, router.strip(), internet=device == internet))
    return found


def linux_links(run: Run) -> List[Link]:
    _, text = run(["ip", "-4", "route", "show", "default"])
    found: List[Link] = []
    seen = set()
    for router, device in re.findall(r"default via (\S+) dev (\S+)", text):
        if device not in seen:
            seen.add(device)
            found.append(Link(device, device, router, internet=not found))
    return found


def links(run: Run, mac: bool) -> List[Link]:
    found = mac_links(run) if mac else linux_links(run)
    named = boxes()
    for link in found:
        link.box = named.get(link.router, "")
    return found


def shown(link: Link) -> str:
    notes = [n for n in (f"{link.box} (your box)" if link.box else "", "internet now" if link.internet else "") if n]
    label = link.service if link.service == link.device else f"{link.service} ({link.device})"
    return f"{label}   router {link.router}" + (f"   {', '.join(notes)}" if notes else "")


def kept(run: Run, service: str) -> List[Tuple[str, str, str]]:
    """A macOS network service's own routes (networksetup sets them as one list)."""
    _, text = run(["networksetup", "-getadditionalroutes", service])
    ip = r"(\d+\.\d+\.\d+\.\d+)"
    return re.findall(rf"^\s*{ip}\s+{ip}\s+{ip}\s*$", text, re.M)


def set_kept(sudo: Sudo, service: str, routes: List[Tuple[str, str, str]]) -> int:
    return sudo(["networksetup", "-setadditionalroutes", service, *[x for r in routes for x in r]])


def has_route(run: Run) -> bool:
    """macOS: a route of its own for pucknet (netstat writes it 10.102/16)."""
    short = f"{DEST.split('.')[0]}.{DEST.split('.')[1]}/{NET.prefixlen}"
    return any(line.split()[:1] == [short] for line in run(["netstat", "-rn", "-f", "inet"])[1].splitlines())


def add(link: Link, keep: bool, run: Run, sudo: Sudo, mac: bool) -> None:
    if mac:
        if has_route(run):                                    # an old one, wherever it went
            sudo(["route", "-n", "delete", "-net", PUCKNET_NET])
        rc = sudo(["route", "-n", "add", "-net", PUCKNET_NET, link.router])
    else:
        rc = sudo(["ip", "route", "replace", PUCKNET_NET, "via", link.router, "dev", link.device])
    if rc:
        die(f"the route wasn't added (exit {rc})")
    where = f"{link.box}, " if link.box else ""
    log(f"{PUCKNET_NET} goes through {where}{link.router} ({link.device}) now")
    if keep:
        if not mac:
            log("kept routes are macOS's only here: on Linux, add it to the network's own settings")
            return
        routes = [r for r in kept(run, link.service) if r[:2] != (DEST, MASK)]
        if set_kept(sudo, link.service, routes + [(DEST, MASK, link.router)]):
            die("the route is there for now, but wasn't kept")
        log(f"kept on {link.service}: back whenever that adapter is up")


def status(run: Run, mac: bool) -> None:
    if mac:
        _, text = run(["route", "-n", "get", PROBE])
        gw, dev = re.search(r"gateway: (\S+)", text), re.search(r"interface: (\S+)", text)
        out(f"{PUCKNET_NET} goes through {gw.group(1) if gw else 'no gateway'} ({dev.group(1) if dev else '?'})")
        for link in links(run, mac):
            for r in kept(run, link.service):
                if r[:2] == (DEST, MASK):
                    out(f"kept on {link.service}: through {r[2]}")
    else:
        _, text = run(["ip", "route", "get", PROBE])
        out(text.strip() or f"{PUCKNET_NET}: no route")


def remove(run: Run, sudo: Sudo, mac: bool) -> None:
    if not mac:
        sudo(["ip", "route", "del", PUCKNET_NET])
        return
    if has_route(run):
        sudo(["route", "-n", "delete", "-net", PUCKNET_NET])
    for link in links(run, mac):
        routes = kept(run, link.service)
        if (any(r[:2] == (DEST, MASK) for r in routes)
                and set_kept(sudo, link.service, [r for r in routes if r[:2] != (DEST, MASK)]) == 0):
            log(f"no longer kept on {link.service}")


def find(found: List[Link], what: str) -> Link:
    for link in found:
        if what in (link.device, link.box, link.service):
            return link
    die(f"no link '{what}' (one of: {', '.join(link.box or link.device for link in found) or 'none with a router'})")
    raise AssertionError        # not reached


def main(argv: Optional[List[str]] = None, run: Run = run_capture, sudo: Sudo = run_sudo,
         ask: Callable[[str], str] = tty_line) -> int:
    set_prog(PROG)
    try:
        return command(sys.argv[1:] if argv is None else argv, run, sudo, ask)
    except Stop as e:
        sys.stdout.flush()
        if e.text:
            print(e.text, file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130


def command(args: List[str], run: Run, sudo: Sudo, ask: Callable[[str], str]) -> int:
    mac = is_mac(run)
    cmd = args[0] if args else ""
    if cmd in ("-h", "--help", "help"):
        out(USAGE)
        return 0
    if cmd == "status" and len(args) == 1:
        status(run, mac)
    elif cmd == "remove" and len(args) == 1:
        remove(run, sudo, mac)
    elif cmd == "add" and len(args) in (2, 3) and args[2:] in ([], ["now"], ["keep"]):
        add(find(links(run, mac), args[1]), args[2:] == ["keep"], run, sudo, mac)
    elif not args:
        if not have_tty():
            die(f"the list needs a terminal: {PROG} add <device|box> [now|keep]")
        found = links(run, mac)
        if not found:
            die("no link with a router: plug into one of your boxes first")
        pick = menu.choose(ask, f"Through which link does {PUCKNET_NET} go?",
                           [(str(i), shown(link)) for i, link in enumerate(found, 1)])
        link = found[int(pick) - 1]
        how = menu.choose(ask, "For now, or kept?", [("1", "for now (gone at reboot)"),
                                                     ("2", "kept (back whenever that adapter is up)" if mac
                                                      else "kept (macOS only: for now here)")])
        add(link, how == "2", run, sudo, mac)
    else:
        die(USAGE)
    return 0
