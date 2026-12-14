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

from ..const import DEVICE_NETS, PUCKNET_NET, TPK_NETS
from . import home
from .applctl import (
    OFF_MARK,
    OPEN_FLAG,
    PORT_AS_UPLINK,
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


def mark_network(file: str, name: str, on: bool, write: bool = True) -> bool:
    """wifi.conf's line for <name> marked on (no leading !) or off (!: saved on the box, never
    joined). The file's other lines stay as they are. True when it changed (<write> False:
    would change; nothing written, a name not listed still stops)."""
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
    if changed and write:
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
    return "disabled" if off else "enabled"


def push_change(n: Net, got: Optional[Net]) -> str:
    """What a sync does to <n> on the box (<got>: the box's own, None when it hasn't it): "" for
    nothing."""
    if got is None or not got.box:
        return "add it"
    if got.off != n.off:
        return "disable it" if n.off else "enable it"
    return "new password" if got.pw != n.pw else ""


def box_gone(said: str) -> List[str]:
    """wifi-export's GONE lines: what a wifi edit sync deletes on the box that isn't one of its
    networks (a router's own Travelmate entry with no station, a station no entry names)."""
    return [row.split("\t", 1)[1] for row in said.splitlines() if row.startswith("GONE\t")]


def edit_menu(text: str, have: Dict[str, Net], ask: Callable[[str], str], secret: Callable[[str], str],
              box: str = "the box", kind: str = "router") -> Tuple[str, List[str], str]:
    """wifi edit's menu, in <kind>'s words (router or puck). wifi.conf is the list (<text>, in
    its order): each network numbered, with wifi.conf's state (enabled, disabled), the box's
    now (<have>, from wifi-export: enabled, disabled, not configured; connected) and what a
    sync does to it there (add it, remove it, enable it, disable it, new password; blank: it
    matches). A network only the box has follows, "not listed": a sync removes it, unless it's
    kept. A number: enable/disable, remove, new password, use the box's; a) add, r) start over
    from the box's list, s) sync (save wifi.conf and push it), q) quit. The new wifi.conf, what
    changes (wifi.conf's, then the box's), and how it ended: push or quit (quit: <text>)."""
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
        try:
            pw = secret(f"password for '{name}' (not shown as you type): ") if kind == "1" else ""
        except EOFError:        # Ctrl-D: back, not a traceback
            out("")
            return None
        problem = network_problem(name, pw)
        if problem:
            out(f"  {problem}: unchanged")
            return None
        return pw

    def router(n: Net) -> str:
        got = have.get(n.name)
        return (onoff(got.off) if got else "not configured") + (", connected" if got and got.connected else "")

    def mine(n: Net) -> str:
        return onoff(n.off) if n in conf else "not listed"

    def on_sync(n: Net) -> str:
        if n in conf:
            return push_change(n, have.get(n.name))
        return "remove it, once it's off it" if n.connected else "remove it"

    def listable(n: Net) -> bool:
        """The box's network can go in wifi.conf as it is (list rules: a key the box took that
        the list refuses, a name a line would misread); said when it can't."""
        problem = network_problem(n.name, n.pw)
        if problem:
            out(f"  '{n.name}' stays off the list: {problem}")
        return not problem

    while True:
        names = {n.name for n in conf}
        rows = conf + [n for name, n in have.items() if name not in names]
        theirs = [Net(n.name, n.pw, n.off) for n in have.values()]
        dirty = [n.line() for n in conf] != list(start.values())
        pending = any(on_sync(n) for n in rows)
        order = not pending and [n.line() for n in theirs] != [n.line() for n in conf]
        width = max([len(n.name) for n in rows] + [10])
        keys = len(str(len(rows)))
        c1 = max([len(mine(n)) for n in rows] + [len("wifi.conf")])
        c2 = max([len(router(n)) for n in rows] + [len(f"{kind} now")])
        options = [(str(i), f"{'':<{keys - len(str(i))}}{n.name:<{width}}  {mine(n):<{c1}}  "
                            f"{router(n):<{c2}}  {on_sync(n)}".rstrip()) for i, n in enumerate(rows, 1)]
        options += [("a", "add a network")]
        if have and (pending or order):
            options += [("r", f"start over from the {kind}'s list")]
        options += [("s", f"sync: save wifi.conf and push it to {box}"),
                    ("q", "quit, changes lost" if dirty else "quit")]
        head = f"{'':<{keys + 4}}{'':<{width}}  {'wifi.conf':<{c1}}  {kind + ' now':<{c2}}  on sync"
        below = f"\n  (the {kind} has them in another order; sync puts them in this one)" if order else ""
        key = (f"After a sync the {kind} matches wifi.conf.\n"
               "  disabled: kept with its password, never joined.  remove: gone from both.")
        a = choose(ask, f"Wi-Fi for {box}, tried in this order. {key}{below}\n{head}", options)
        if a == "q":
            if dirty and choose(ask, "Quit? Your changes here are lost (nothing was saved).",
                                [("1", "yes, quit"), ("2", "no, back to the list")]) != "1":
                continue
            return text, [], "quit"
        if a == "s":
            break
        if a == "r":
            conf[:] = [n for n in theirs if listable(n)]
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
        got = have.get(n.name)
        if n not in conf:
            b = choose(ask, f"{n.name}: not listed in wifi.conf, {onoff(n.off)} on {box} (sync removes it)",
                       [("1", f"keep it: add it to wifi.conf, {onoff(n.off)} as on the {kind}"), ("b", "back")])
            if b == "1" and listable(n):
                conf.append(Net(n.name, n.pw, n.off))
            continue
        there = onoff(got.off) if got else "not configured"
        theirs_opt = []
        if got is not None and (got.off != n.off or got.pw != n.pw):
            theirs_opt = [("4", f"use the {kind}'s: {onoff(got.off)}" + (", its password" if got.pw != n.pw else ""))]
        b = choose(ask, f"{n.name}: {onoff(n.off)} in wifi.conf, {there} on {box}",
                   [("1", "enable it" if n.off else "disable it"), ("2", "remove it"), ("3", "new password")]
                   + theirs_opt + [("b", "back")])
        if b == "1":
            n.off = not n.off
        elif b == "2":
            conf.remove(n)
        elif b == "3":
            typed = password(n.name)
            if typed is not None:
                n.pw = typed
        elif b == "4" and got is not None and listable(got):
            n.off, n.pw = got.off, got.pw
    now = {n.name: n for n in conf}
    said = []
    for name, line in start.items():
        if name not in now:
            said.append(f"'{name}': removed")
        elif now[name].line() != line:
            was_off = line.startswith(OFF_MARK)
            n = now[name]
            said.append(f"'{name}': " + (f"{onoff(was_off)} → {onoff(n.off)}" if n.off != was_off else "new password"))
    said += [f"'{n.name}': added, {onoff(n.off)}" for n in conf if n.name not in start]
    kept = [n.name for n in conf if n.name in start]
    if kept != [name for name in start if name in now]:
        said.append("the order")
    said = [f"wifi.conf: {x}" for x in said]
    uplink = f"it's the {kind}'s uplink now"
    for n in conf:
        got = have.get(n.name)
        if got is None:
            said.append(f"{box}: '{n.name}': added, {onoff(n.off)}")
        elif got.off != n.off:
            said.append(f"{box}: '{n.name}': {onoff(got.off)} → {onoff(n.off)}"
                        + (f" ({uplink}: it stays connected till it isn't)" if got.connected and n.off else ""))
        elif got.pw != n.pw:
            said.append(f"{box}: '{n.name}': new password"
                        + (f" (careful: {uplink}; a wrong one cuts it off)" if got.connected else ""))
    said += [f"{box}: '{name}': " + (f"removed once it's off it ({uplink})" if got.connected else "removed")
             for name, got in have.items() if name not in now]
    both = [n.name for n in conf if n.name in have]
    if both != [name for name in have if name in now]:
        said.append(f"{box}: the order, to wifi.conf's")
    # wifi.conf: its own lines where they were; the networks, in the list's order, in the
    # network lines' places; any more after the last.
    new, queue = [], [n.line() for n in conf]
    for line in lines:
        if not network_name(line):
            new.append(line)
        elif queue:
            new.append(queue.pop(0))
    last = max([i for i, line in enumerate(new) if network_name(line)], default=len(new) - (new[-1:] == [""]) - 1)
    new[last + 1:last + 1] = queue
    return "\n".join(new), said, "push"


def cmd_wifi_edit(box: Box) -> None:
    """wifi edit: edit_menu over the box's wifi.conf and what the box has (wifi-export), at the
    terminal. Sync: wifi.conf written, then the box made exactly it (wifi-sync, WIFI_EXACT=1:
    the router's own entries go, unless kept into wifi.conf). What changes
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
    if box.dry:
        log(f"[dry-run] {box.box_name()} isn't asked: its column shows nothing, and nothing is saved or pushed")
    have, notes = box_networks(said)
    gone = box_gone(said)
    for note in notes:
        out(f"note: {note}")
    for g in gone:
        out(f"note: on {box.box_name()}, not a network in the list: {g} (a sync removes it)")
    import getpass
    new, changes, end = edit_menu(text, have, tty_line, getpass.getpass, box.box_name(), box.box_kind())
    changes += [f"{box.box_name()}: {g}: removed" for g in gone]
    if end == "quit":
        log(f"nothing saved; {shown(file)} and {box.box_name()} are as they were")
        return
    if not any(network_name(line) for line in new.split("\n")):
        die(f"no networks left to push: {prog()} wifi remove all takes every one off the {box.box_kind()} "
            "(nothing was saved)")
    if not changes:
        log(f"nothing to sync: {shown(file)} and {box.box_name()} match")
        return
    for line in new.split("\n"):              # the list's rules, before anything is asked or written
        name = network_name(line)
        problem = name and network_problem(name, line[line.startswith(OFF_MARK):].split("::", 1)[1])
        if problem:
            die(f"{problem} (nothing was saved)")
    out("what changes:")
    for x in changes:
        out(f"  {x}")
    what = f"save {shown(file)} and push it to {box.box_name()}"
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
    box.extra["WIFI_LIST"] = wifi_list_or_stop(wifi_list(box), file, prog())
    box.extra["WIFI_CAPTIVE"] = wifi_captive(file)
    box.extra["WIFI_EXACT"] = "1"
    box.must(box.box_step("wifi-sync")[0])
    box.extra["WIFI_LIST"] = box.extra["WIFI_CAPTIVE"] = box.extra["WIFI_EXACT"] = ""
    log(f"{box.box_name()}'s Wi-Fi is {shown(file)}'s list now")


def sync_wifi(box: Box, asked: bool = False) -> None:
    """wifi sync: wifi.conf's list onto the box (<asked>: confirm_takeover already was)."""
    box.extra["WIFI_LIST"] = wifi_list_or_stop(wifi_list(box), home.appliance_wifi(box.box_name()), prog())
    box.extra["WIFI_CAPTIVE"] = wifi_captive(home.appliance_wifi(box.box_name()))   # Travelmate's
    if not asked:
        confirm_takeover(box)
    box.must(box.box_step("wifi-sync")[0])
    box.extra["WIFI_LIST"] = box.extra["WIFI_CAPTIVE"] = ""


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
        mark_network(file, args[1], sub == "on", write=False)   # a name not listed stops before asking
        confirm_takeover(box)                 # before wifi.conf changes: a no leaves both as they were
        if mark_network(file, args[1], sub == "on"):
            log(f"{shown(file)}: '{args[1]}' {sub}" + ("" if sub == "on" else " (saved on the box, never joined)"))
        else:
            log(f"'{args[1]}' was {sub} in {shown(file)} already")
        sync_wifi(box, asked=True)
    elif sub == "sync" and len(args) == 1:
        sync_wifi(box)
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
        pw = wifi_password(names[0], OPEN_FLAG in args)
        confirm_takeover(box)                 # before wifi.conf changes: a no leaves both as they were
        add_network(file, names[0], pw)
        log(f"{shown(file)}: '{names[0]}' first in the list")
        sync_wifi(box, asked=True)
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
    if where == "priority":
        return port_priority(box, args[1:])
    if len(args) > 1 or where not in ("", "wan", "lan"):
        die(f"{prog()} port [wan|lan | priority [high|low]]")
    moves = not box.dry and box.box_takes_over()     # OpenWrt; a Pi puck's step says why it can't
    said = box.box_step("port", capture=True)[1] if (moves or not where) else ""
    role, wanport = result("PORT", said), result("WANPORT", said)
    prio = PRIORITY_SAID.get(result("PRIORITY", said), "")
    as_uplink = f" (as the uplink, priority {prio})" if prio else ""
    set_as = PORT_AS_UPLINK.get(result("PRIORITY", said), "the uplink")
    if not where:
        out(f"{box.box_name()}: " + {
            "wan": f"the ethernet port is {set_as}",
            "lan": f"the ethernet port is the {box.box_kind()}'s LAN{as_uplink}",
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


PRIORITY_SAID = {"low": "low, Wi-Fi first", "high": "high, ahead of Wi-Fi"}


def port_priority(box: Box, args: List[str]) -> bool:
    """A one-port box's port as an uplink against Wi-Fi (owrt-port priority): low, the
    default, behind Wi-Fi (a backup, and the way to chain boxes with pucknet); high, ahead
    of it while its cable is live. Kept on the box; no word: which it is."""
    if len(args) > 1 or (args and args[0] not in ("high", "low")):
        die(f"{prog()} port priority [high|low]")
    if not args:
        said = box.box_step("port", "priority", capture=True)[1]
        prio = PRIORITY_SAID.get(result("PRIORITY", said), "unknown")
        out(f"{box.box_name()}: the ethernet port's priority as the uplink: {prio}")
        return False
    box.must(box.box_step("port", "priority", args[0])[0])
    return False


def lan_address(text: str) -> ipaddress.IPv4Interface:
    """A box's new LAN address, <address>/<bits>: private IPv4, a /16 to /30, the box's own
    address (not the network's or its broadcast), clear of the tools' ranges (NETWORKS.md:
    the devices', tunnel-puck's and pucknet's) and of every puck's own-LAN map, which devices reach
    through a tunnel and so mustn't have as their own LAN. The box checks its uplink's."""
    try:
        a = ipaddress.ip_interface(text)
    except ValueError:
        a = None
    if (not isinstance(a, ipaddress.IPv4Interface) or "/" not in text or not a.ip.is_private
            or not 16 <= a.network.prefixlen <= 30 or a.ip in (a.network.network_address, a.network.broadcast_address)):
        die(f"lan wants the box's address and its network's size, a private one like 192.168.100.1/24 (got: {text})")
    taken = [("the servers' device networks", DEVICE_NETS)] + [("tunnel-puck's", n) for n in TPK_NETS]
    taken.append(("pucknet's (the link between the boxes)", PUCKNET_NET))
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
