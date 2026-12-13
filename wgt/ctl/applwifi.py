"""The Wi-Fi, access-point, web-page, port and LAN commands both appliance tools run (tpk-ctl
and wrt-ctl: wifi, ap, https, port, lan), one implementation. A tool hands over its box (Box): its name, what it is
(puck, router), how it runs one of the box's own steps (puck.sh or router.sh: wifi-list,
ap-sync, ...) with the values it sends (extra), and whether Travelmate takes the
stations over there. What the steps do on the box is openwrt-lib.sh's (or a Pi's
NetworkManager steps); this is the front: the lists read and checked, the password
asked for, the takeover asked about."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
from typing import Callable, Dict, List, Optional, Protocol, Tuple

from ..const import DEVICE_NETS, TPK_NETS
from . import home
from .applctl import (
    OFF_MARK,
    OPEN_FLAG,
    ask_yes,
    die,
    have_tty,
    log,
    network_problem,
    out,
    prog,
    read_list,
    read_settings,
    replace_file,
    result,
    shown,
    tty_line,
    wifi_captive,
    wifi_list_or_stop,
    wifi_password,
    write_private,
)
from .menu import choose


class Box(Protocol):
    """What a tool gives these commands."""
    extra: Dict[str, str]                  # the values sent with a step (WIFI_LIST, AP_SSID, ...)
    dry: bool

    def box_name(self) -> str: ...
    def box_kind(self) -> str: ...         # "puck" or "router", in messages
    def box_step(self, step: str, *args: str, capture: bool = False) -> Tuple[int, str]: ...
    def box_takes_over(self) -> bool: ...  # OpenWrt: Travelmate switches the stations
    def must(self, rc: int) -> None: ...
    def example(self, name: str) -> str: ...   # appliances/<name>.example, in this checkout


def wifi_list(box: Box) -> str:
    """The box's Wi-Fi list (fleet/appliances/<name>/wifi.conf), checked, most preferred first."""
    file = home.appliance_wifi(box.box_name())
    return read_list(file, f"no Wi-Fi list for {box.box_name()}: cp {shown(box.example('wifi.conf'))} "
                           f"{shown(file)} ({prog()} new {box.box_name()} --wifi makes it), and fill it in")


def ap_list(box: Box) -> str:
    file = home.appliance_ap(box.box_name())
    return read_list(file, f"no access point list for {box.box_name()}: cp {shown(box.example('ap.conf'))} "
                           f"{shown(file)}, one name::password per line (the first is the one on)", bands=True)


def confirm_takeover(box: Box) -> None:
    """Before Wi-Fi changes where Travelmate takes the stations over (OpenWrt): name the
    router's own it would switch, and ask (TPK_YES=1 or WRT_YES=1: yes)."""
    if box.dry or not box.box_takes_over():
        return
    others = [n for n in box.box_step("wifi-foreign", capture=True)[1].splitlines() if n]
    if not others or os.environ.get("TPK_YES") == "1" or os.environ.get("WRT_YES") == "1":
        return
    if not ask_yes(f"On {box.box_name()}, Travelmate takes charge of the Wi-Fi: it switches {', '.join(others)} "
                   "on and off as it uses them (wifi remove all puts them as they were). Continue?"):
        die(f"stopped; the {box.box_kind()}'s Wi-Fi is as it was")


def network_name(line: str) -> str:
    """A wifi.conf line's network name ("" for a comment or a captive= line); ! isn't part of it."""
    if line.startswith("#") or "::" not in line:
        return ""
    return line[line.startswith(OFF_MARK):].split("::", 1)[0]


def drop_network(file: str, name: str) -> bool:
    """<name>'s lines out of wifi.conf (a missing file: nothing to do); the rest stays as it
    is. True when it changed."""
    if not os.path.exists(file):
        return False
    with open(file, encoding="utf-8") as f:
        lines = f.read().split("\n")
    kept = [line for line in lines if network_name(line) != name]
    if len(kept) == len(lines):
        return False
    replace_file(file, "\n".join(kept))
    return True


def add_network(file: str, name: str, pw: str) -> None:
    """<name> into wifi.conf as its first network (the most preferred), on: any line it had
    goes (a new password replaces the old). Comments, captive= and the rest stay in order;
    a missing file is made (mode 600: it holds passwords)."""
    lines: List[str] = []
    if os.path.exists(file):
        with open(file, encoding="utf-8") as f:
            lines = [line for line in f.read().split("\n") if network_name(line) != name]
    while lines and lines[-1] == "":
        lines.pop()
    first = next((i for i, line in enumerate(lines) if network_name(line)), len(lines))
    lines.insert(first, f"{name}::{pw}")
    write_private(file, "\n".join(lines) + "\n")


def mark_network(file: str, name: str, on: bool) -> bool:
    """wifi.conf's line for <name> marked on (no leading !) or off (!: saved on the box, never
    joined). The file's other lines stay as they are. True when it changed."""
    try:
        with open(file, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        die(f"no Wi-Fi list for that box ({shown(file)})")
    found = [i for i, line in enumerate(lines) if network_name(line) == name]
    if not found:
        die(f"'{name}' isn't in {shown(file)} (wifi add {name}, or wifi edit, puts it there)")
    changed = False
    for i in found:
        want = lines[i][1:] if lines[i].startswith(OFF_MARK) else lines[i]
        want = want if on else OFF_MARK + want
        changed = changed or want != lines[i]
        lines[i] = want
    if changed:
        replace_file(file, "\n".join(lines))
    return changed


class Net:
    """One network in wifi edit: its name and password, enabled or not, and what the box has
    of it (box: "enabled", "disabled" or "" for nothing yet; connected: the uplink now)."""
    def __init__(self, name: str, pw: str, off: bool, box: str = "", connected: bool = False, listed: bool = True):
        self.name, self.pw, self.off, self.box, self.connected, self.listed = name, pw, off, box, connected, listed

    def line(self) -> str:
        return f"{OFF_MARK if self.off else ''}{self.name}::{self.pw}"


def box_networks(said: str) -> Tuple[Dict[str, Net], List[str]]:
    """The box's wifi-export: its networks by name (enabled if any entry for it is), and its
    notes."""
    have: Dict[str, Net] = {}
    notes = []
    for row in said.splitlines():
        f = row.split("\t", 3)
        if f[0] == "NOTE" and len(f) > 1:
            notes.append(f[1])
        elif f[0] == "WIFI" and len(f) == 4 and "::" in f[3]:
            name, pw = f[3].split("::", 1)
            n = have.setdefault(name, Net(name, pw, True, "disabled", listed=False))
            if f[1] == "1":
                n.off, n.box = False, "enabled"
            n.connected = n.connected or f[2] == "1"
    return have, notes


def onoff(off: bool) -> str:
    return "off" if off else "on"


def push_change(n: Net, got: Optional[Net]) -> str:
    """What a push does to <n> on the box (<got>: the box's own, None when it hasn't it): "" for
    nothing."""
    if got is None or not got.box:
        return f"added, {onoff(n.off)}"
    if got.off != n.off:
        return f"{onoff(got.off)} → {onoff(n.off)}"
    return "new password" if got.pw != n.pw else ""


def edit_menu(text: str, have: Dict[str, Net], ask: Callable[[str], str], secret: Callable[[str], str],
              box: str = "the box") -> Tuple[str, List[str], str]:
    """wifi edit's menu. wifi.conf is the list (<text>, in its order): each network numbered,
    with two columns, wifi.conf's on/off and the box's now (<have>, from wifi-export: on, off,
    - for not there; connected). A network only the box has follows, "-" in wifi.conf: a push
    removes it, unless it's kept (it joins wifi.conf as the box has it). A number: turn it
    on/off, new password, delete, take the box's (a box-only one: keep it); a) add, r) copy the
    box's list in, p) save and push, s) save, q) quit. A change not saved yet is marked "*".
    The new wifi.conf, what changes (wifi.conf's, then at a push the box's), and how it ended:
    push, save or quit (quit: <text>)."""
    lines = text.split("\n")
    conf: List[Net] = []
    for line in lines:
        if network_name(line):
            off = line.startswith(OFF_MARK)
            name, pw = line[off:].split("::", 1)
            conf.append(Net(name, pw, off))
    start = {n.name: n.line() for n in conf}

    def password(name: str) -> Optional[str]:
        kind = choose(ask, f"'{name}':", [("1", "it has a password"), ("2", "open, no password"), ("b", "back")])
        if kind == "b":
            return None
        pw = secret(f"password for '{name}' (not shown as you type): ") if kind == "1" else ""
        problem = network_problem(name, pw)
        if problem:
            out(f"  {problem}: unchanged")
            return None
        return pw

    def router(n: Net) -> str:
        got = have.get(n.name)
        return (onoff(got.off) if got else "-") + (", connected" if got and got.connected else "")

    def mine(n: Net) -> str:
        """wifi.conf's: on or off, "*" when changed here and not saved yet."""
        if n not in conf:
            return "-"
        was = start.get(n.name)
        pw = ", new password" if was is not None and was.split("::", 1)[1] != n.pw else ""
        return onoff(n.off) + pw + (" *" if was != n.line() else "")

    while True:
        names = {n.name for n in conf}
        rows = conf + [n for name, n in have.items() if name not in names]

        width = max([len(n.name) for n in rows] + [10])
        keys = len(str(len(rows)))
        c1 = max([len(mine(n)) for n in rows] + [len("wifi.conf")])
        c2 = max([len(router(n)) for n in rows] + [len("router now")])
        options = []
        for i, n in enumerate(rows, 1):
            note = "  (a push removes it)" if n.name not in names else ""
            options.append((str(i), f"{'':<{keys - len(str(i))}}{n.name:<{width}}  {mine(n):<{c1}}  "
                                    f"{router(n):<{c2}}{note}".rstrip()))
        dirty = [n.line() for n in conf] != list(start.values())
        theirs = [Net(n.name, n.pw, n.off) for n in have.values()]
        options += [("a", "add a network")]
        if have and [n.line() for n in theirs] != [n.line() for n in conf]:
            options += [("r", f"copy {box}'s list into wifi.conf")]
        options += [("p", f"save, then push wifi.conf to {box}"), ("s", "save"),
                    ("q", "quit, unsaved changes lost" if dirty else "quit")]
        head = f"{'':<{keys + 4}}{'':<{width}}  {'wifi.conf':<{c1}}  router now"
        flag = "  * = changed, not saved yet" if dirty else ""
        a = choose(ask, f"Wi-Fi for {box}, most preferred first.{flag}\n{head}", options)
        if a == "q":
            return text, [], "quit"
        if a in ("p", "s"):
            break
        if a == "r":
            conf[:] = theirs
            continue
        if a == "a":
            name = ask("network name (blank: back): ").strip()
            if not name:
                continue
            typed = password(name)
            if typed is None:
                continue
            same = [n for n in conf if n.name == name]
            if same:
                same[0].pw, same[0].off = typed, False
            else:
                conf.append(Net(name, typed, False))
            continue
        n = rows[int(a) - 1]
        if n.name not in names:
            b = choose(ask, f"{n.name}: only on {box}; a push removes it",
                       [("1", f"keep it: add it to wifi.conf, {onoff(n.off)} as on {box}"), ("b", "back")])
            if b == "1":
                conf.append(Net(n.name, n.pw, n.off))
            continue
        got = have.get(n.name)
        differs = got is not None and (got.off != n.off or got.pw != n.pw)
        b = choose(ask, f"{n.name}: {onoff(n.off)} in wifi.conf",
                   [("1", "turn it off" if not n.off else "turn it on"), ("2", "new password"),
                    ("3", "delete it from wifi.conf")]
                   + ([("4", f"take {box}'s: {onoff(got.off)}" + (", its password" if got.pw != n.pw else ""))]
                      if got is not None and differs else []) + [("b", "back")])
        if b == "4" and got is not None:
            n.off, n.pw = got.off, got.pw
        elif b == "1":
            n.off = not n.off
        elif b == "2":
            typed = password(n.name)
            if typed is not None:
                n.pw = typed
        elif b == "3":
            conf.remove(n)
    now = {n.name: n for n in conf}
    said = []
    for name, line in start.items():
        if name not in now:
            said.append(f"'{name}': deleted")
        elif now[name].line() != line:
            was_off = line.startswith(OFF_MARK)
            n = now[name]
            said.append(f"'{name}': " + (f"{onoff(was_off)} → {onoff(n.off)}" if n.off != was_off else "new password"))
    said += [f"'{n.name}': added, {onoff(n.off)}" for n in conf if n.name not in start]
    said = [f"wifi.conf: {x}" for x in said]
    if a == "p":
        said += [f"{box}: '{n.name}': {c}" for n in conf for c in [push_change(n, have.get(n.name))] if c]
        said += [f"{box}: '{name}': removed" for name in have if name not in now]
    # wifi.conf: its own lines where they were, networks in their places, new ones after the last.
    new, placed = [], set()
    for line in lines:
        name = network_name(line)
        if not name:
            new.append(line)
        elif name in now:
            new.append(now[name].line())
            placed.add(name)
    extra = [n.line() for n in conf if n.name not in placed]
    last = max([i for i, line in enumerate(new) if network_name(line)], default=len(new) - (new[-1:] == [""]) - 1)
    new[last + 1:last + 1] = extra
    return "\n".join(new), said, "push" if a == "p" else "save"


def cmd_wifi_edit(box: Box) -> None:
    """wifi edit: edit_menu over the box's wifi.conf and what the box has (wifi-export), at the
    terminal. Push: wifi.conf written, then the box made exactly it (wifi-sync, WIFI_EXACT=1:
    the router's own entries go, unless kept into wifi.conf); save: wifi.conf only. What changes
    is shown and confirmed (1) yes, 2) no) first; WRT_YES/TPK_YES don't answer it."""
    file = home.appliance_wifi(box.box_name())
    if not have_tty():
        die(f"{prog()} wifi edit asks questions: run it at a terminal (else wifi add, wifi on|off <name>)")
    if os.path.exists(file):
        read_list(file, "")                              # checked first: a bad line stops before any question
        with open(file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = ""
    rc, said = box.box_step("wifi-export", capture=True)
    box.must(rc)
    have, notes = box_networks(said)
    for note in notes:
        out(f"note: {note}")
    import getpass
    new, changes, end = edit_menu(text, have, tty_line, getpass.getpass, box.box_name())
    if end == "quit":
        log(f"nothing saved; {shown(file)} and {box.box_name()} are as they were")
        return
    left = any(network_name(line) for line in new.split("\n"))
    if end == "push" and not left:
        die(f"no networks left to push: {prog()} wifi remove all takes every one off the {box.box_kind()} "
            "(nothing was saved)")
    if not changes:
        log(f"nothing changed; {shown(file)} is as it was" + (f", and {box.box_name()} has it already"
                                                               if end == "push" else ""))
        return
    out("what changes:")
    for x in changes:
        out(f"  {x}")
    what = f"save {shown(file)}" + (f" and push it to {box.box_name()}" if end == "push" else "")
    if box.dry:
        log(f"[dry-run] would {what}")
        return
    if choose(tty_line, f"{what[0].upper()}{what[1:]}?", [("1", "yes"), ("2", "no, nothing saved")]) != "1":
        die(f"stopped; {shown(file)} and the {box.box_kind()} are as they were")
    if new != text:
        if os.path.exists(file):
            replace_file(file, new)
        else:
            home.make_dir(os.path.dirname(file))
            write_private(file, new)
        log(f"wrote {shown(file)}")
    if end == "push":
        box.extra["WIFI_LIST"] = wifi_list_or_stop(wifi_list(box), file, prog())
        box.extra["WIFI_CAPTIVE"] = wifi_captive(file)
        box.extra["WIFI_EXACT"] = "1"
        box.must(box.box_step("wifi-sync")[0])
        box.extra["WIFI_LIST"] = box.extra["WIFI_CAPTIVE"] = box.extra["WIFI_EXACT"] = ""
        log(f"{box.box_name()}'s Wi-Fi is {shown(file)}'s list now")


def cmd_wifi(box: Box, args: List[str]) -> None:
    sub = args[0] if args else "list"
    if sub == "list" and len(args) <= 1:
        box.must(box.box_step("wifi-list")[0])
    elif sub == "edit" and len(args) == 1:
        cmd_wifi_edit(box)
    elif sub in ("on", "off") and len(args) == 2:
        file = home.appliance_wifi(box.box_name())
        if box.dry:
            log(f"[dry-run] would mark '{args[1]}' {sub} in {shown(file)}, then wifi sync")
            return
        if mark_network(file, args[1], sub == "on"):
            log(f"{shown(file)}: '{args[1]}' {sub}" + ("" if sub == "on" else " (saved on the box, never joined)"))
        else:
            log(f"'{args[1]}' was {sub} in {shown(file)} already")
        cmd_wifi(box, ["sync"])
    elif sub == "sync" and len(args) == 1:
        box.extra["WIFI_LIST"] = wifi_list_or_stop(wifi_list(box), home.appliance_wifi(box.box_name()), prog())
        box.extra["WIFI_CAPTIVE"] = wifi_captive(home.appliance_wifi(box.box_name()))   # Travelmate's
        confirm_takeover(box)
        box.must(box.box_step("wifi-sync")[0])
        box.extra["WIFI_LIST"] = box.extra["WIFI_CAPTIVE"] = ""
    elif sub == "add":
        # Into wifi.conf first (the most preferred), then pushed: the box and the list stay
        # the same, so a later sync doesn't take it off again.
        names = [a for a in args[1:] if a != OPEN_FLAG]
        if len(names) != 1:
            die(f"{prog()} wifi add <network name> [{OPEN_FLAG}] (the password: asked for, or on stdin)")
        file = home.appliance_wifi(box.box_name())
        if box.dry:
            log(f"[dry-run] would put '{names[0]}' first in {shown(file)}, then wifi sync")
            return
        add_network(file, names[0], wifi_password(names[0], OPEN_FLAG in args))
        log(f"{shown(file)}: '{names[0]}' first in the list")
        cmd_wifi(box, ["sync"])
    elif sub == "remove" and len(args) == 2:
        # One network: off the box, then out of wifi.conf, so a later sync doesn't bring it
        # back (the box refusing, its uplink right now: the file is left). all: the box only
        # (ethernet only); wifi.conf keeps the list, and wifi sync puts it back.
        file = home.appliance_wifi(box.box_name())
        box.extra["WIFI_SSID"] = args[1]
        box.must(box.box_step("wifi-remove")[0])
        box.extra["WIFI_SSID"] = ""
        if args[1] == "all":
            log(f"{shown(file)} still lists them: wifi sync puts them back")
        elif box.dry:
            log(f"[dry-run] would take '{args[1]}' out of {shown(file)}")
        elif drop_network(file, args[1]):
            log(f"'{args[1]}' is out of {shown(file)} too")
    else:
        die(f"{prog()} wifi [list] | add <name> [{OPEN_FLAG}] | remove <name>|all | on|off <name> | edit | sync")


def cmd_ap(box: Box, args: List[str]) -> None:
    """The Wi-Fi the box broadcasts, from fleet/appliances/<name>/ap.conf (OpenWrt)."""
    sub = args[0] if args else "list"
    if sub == "list" and len(args) <= 1:
        box.must(box.box_step("ap-list")[0])
    elif sub == "sync" and len(args) == 1:
        box.extra["AP_LIST"] = ap_list(box)
        box.must(box.box_step("ap-sync")[0])
        box.extra["AP_LIST"] = ""
    elif sub == "use" and len(args) == 2:
        box.extra["AP_SSID"] = args[1]
        box.must(box.box_step("ap-use")[0])
    else:
        die(f"{prog()} ap [list] | sync | use <name>")


def cmd_https(box: Box, args: List[str]) -> None:
    """HTTPS for the box's web page (LuCI's uhttpd, OpenWrt): on (HTTP is sent to HTTPS) or
    off (plain HTTP only); no argument shows which."""
    if len(args) > 1 or (args and args[0] not in ("on", "off")):
        die(f"{prog()} https [on|off]")
    box.must(box.box_step(f"https-{args[0] if args else 'show'}")[0])


def cmd_port(box: Box, args: List[str]) -> bool:
    """The box's ethernet port (OpenWrt, openwrt-lib.sh's owrt_port): which it is, or move it
    (one port: out of the LAN bridge to be the uplink, or back; two: the wan port the uplink,
    or a second LAN port). Moving a one-port box's port to the uplink asks first (TPK_YES=1
    or WRT_YES=1: yes): a session over that cable ends. True when that's what it did."""
    where = args[0] if args else ""
    if len(args) > 1 or where not in ("", "wan", "lan"):
        die(f"{prog()} port [wan|lan]")
    moves = not box.dry and box.box_takes_over()     # OpenWrt; a Pi puck's step says why it can't
    said = box.box_step("port", capture=True)[1] if (moves or not where) else ""
    role, wanport = result("PORT", said), result("WANPORT", said)
    if not where:
        out(f"{box.box_name()}: " + {
            "wan": "the ethernet port is the uplink",
            "lan": f"the ethernet port is the {box.box_kind()}'s LAN",
            "wanport": f"two ports: the wan port ({wanport}) is the uplink, the other the LAN",
            "wanlan": f"two ports, both LAN: the wan port ({wanport}) is a LAN port (the uplink is Wi-Fi only)",
        }.get(role, "the ethernet port: unknown"))
        return False
    one_port = role in ("wan", "lan")         # two ports: the LAN port is never moved
    other = "a gateway's link (or its Wi-Fi)" if box.box_kind() == "puck" else "its Wi-Fi"
    if (where == "wan" and moves and one_port and role != "wan" and os.environ.get("TPK_YES") != "1"
            and os.environ.get("WRT_YES") != "1" and not ask_yes(
                f"The ethernet port becomes {box.box_name()}'s uplink: what's plugged into it stops being on its "
                f"LAN, so reach it through {other} afterwards. Continue?")):
        die("stopped; the port is as it was")
    box.must(box.box_step("port", where)[0])
    return moves and one_port and where == "wan"


def lan_address(text: str) -> ipaddress.IPv4Interface:
    """A box's new LAN address, <address>/<bits>: private IPv4, a /16 to /30, the box's own
    address (not the network's or its broadcast), clear of the tools' ranges (NETWORKS.md:
    the devices' and tunnel-puck's) and of every puck's own-LAN map, which devices reach
    through a tunnel and so mustn't have as their own LAN. The box checks its uplink's."""
    try:
        a = ipaddress.ip_interface(text)
    except ValueError:
        a = None
    if (not isinstance(a, ipaddress.IPv4Interface) or "/" not in text or not a.ip.is_private
            or not 16 <= a.network.prefixlen <= 30 or a.ip in (a.network.network_address, a.network.broadcast_address)):
        die(f"lan wants the box's address and its network's size, a private one like 192.168.100.1/24 (got: {text})")
    taken = [("the servers' device networks", DEVICE_NETS)] + [("tunnel-puck's", n) for n in TPK_NETS]
    for puck in home.with_role("puck"):
        gws = os.path.join(home.puck_dir(puck), "gateways")
        for n in sorted(os.listdir(gws)) if os.path.isdir(gws) else []:
            m = read_settings(os.path.join(gws, n)).get("JUMP_PUCKLAN_MAP", "") if n.endswith(".conf") else ""
            if m:
                taken.append((f"{puck}'s own LAN as its devices reach it (JUMP_PUCKLAN_MAP, {n[:-5]})", m))
    for what, net in taken:
        if a.network.overlaps(ipaddress.ip_network(net, strict=False)):
            die(f"{a.network} overlaps {net}, {what} (NETWORKS.md): pick another")
    return a


def follow_lan(name: str, old: str, new: str) -> List[str]:
    """The box's settings that reach it at its old LAN address (router.conf's SSH, puck.conf's
    SSH_LAN: user@<old>) now say the new one. Each line keeps its comment; one naming the box
    another way (a hostname) is left as it is. The files changed."""
    done = []
    for path, key in ((os.path.join(home.router_dir(name), "router.conf"), "SSH"),
                      (os.path.join(home.puck_dir(name), "puck.conf"), "SSH_LAN")):
        if not old or not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        pat = re.compile(rf'^(\s*{key}="[^"@]*@){re.escape(old)}(")', re.M)
        if pat.search(text):
            replace_file(path, pat.sub(lambda m: m.group(1) + new + m.group(2), text, count=1))
            done.append(path)
    return done


def _known_host(field: str, host: str) -> bool:
    """A known_hosts line's host field names <host> (on port 22): a list, or hashed (|1|salt|hash)."""
    if field.startswith("|1|"):
        try:
            salt, want = (base64.b64decode(x) for x in field[3:].split("|", 1))
        except ValueError:
            return False
        return hmac.compare_digest(hmac.new(salt, host.encode(), hashlib.sha1).digest(), want)
    return host in field.split(",")


def follow_host_key(old: str, new: str) -> None:
    """The box's host key, as ~/.ssh/known_hosts has it for its old address, known for the new one
    too: the same box answers there, so ssh connects without asking (and the tools' ssh, which
    can't ask, without failing). A different key there already (another box that had that
    address) is left, and said: only the person can tell which is right."""
    path = os.path.join(os.environ.get("HOME", ""), ".ssh", "known_hosts")
    if not old or not os.path.exists(path):
        return
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    keys_for: Dict[str, set] = {old: set(), new: set()}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0].startswith(("#", "@")):
            continue
        for host in keys_for:
            if _known_host(parts[0], host):
                keys_for[host].add((parts[1], parts[2]))
    if not keys_for[old] or keys_for[old] <= keys_for[new]:
        return
    if keys_for[new]:
        log(f"WARN: {shown(path)} has another key for {new} (a box that had it before?): ssh will refuse it "
            f"until that one goes (ssh-keygen -R {new})")
        return
    add = "".join(f"{new} {kind} {key}\n" for kind, key in sorted(keys_for[old]))
    replace_file(path, text + ("" if text.endswith("\n") or not text else "\n") + add)
    log(f"{shown(path)}: the box's host key, known at {old}, now at {new} too")


def cmd_lan(box: Box, args: List[str]) -> None:
    """The box's LAN address (OpenWrt, openwrt-lib.sh's owrt_lan): show it, or set it. Asks
    first (TPK_YES=1 or WRT_YES=1: yes): a session over the LAN ends, and its devices need a
    new lease. Then its settings follow (follow_lan), and ssh's key for it (follow_host_key)."""
    if len(args) > 1:
        die(f"{prog()} lan [<address>/<bits>]")
    if not args:
        rc, said = box.box_step("box-lan", capture=True)
        box.must(rc)
        out(f"{box.box_name()}: its LAN is {result('LAN', said) or 'unknown'}")
        return
    want = lan_address(args[0])
    if box.dry:
        box.box_step("box-lan", want.with_prefixlen)
        return
    if (os.environ.get("TPK_YES") != "1" and os.environ.get("WRT_YES") != "1" and not ask_yes(
            f"{box.box_name()}'s LAN becomes {want.with_prefixlen}: a session over it ends, and devices on it "
            "need a new address (unplug and replug, or renew the lease). Continue?")):
        die("stopped; the LAN is as it was")
    rc, said = box.box_step("box-lan", want.with_prefixlen, capture=True)
    box.must(rc)
    old = result("WAS", said).split("/")[0]
    if old == str(want.ip):
        return
    for path in follow_lan(box.box_name(), old, str(want.ip)):
        log(f"{shown(path)} now reaches {box.box_name()} at {want.ip}")
    follow_host_key(old, str(want.ip))
    log(f"{box.box_name()}'s LAN is {want.with_prefixlen} in a moment; on its LAN, unplug and replug "
        "(or renew the lease) to get an address there")
