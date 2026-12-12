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
from typing import Callable, Dict, List, Protocol, Tuple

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
)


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
        die(f"'{name}' isn't in {shown(file)} (wifi add {name} saves it)")
    changed = False
    for i in found:
        want = lines[i][1:] if lines[i].startswith(OFF_MARK) else lines[i]
        want = want if on else OFF_MARK + want
        changed = changed or want != lines[i]
        lines[i] = want
    if changed:
        replace_file(file, "\n".join(lines))
    return changed


def edit_list(text: str, ask: Callable[[str], str], secret: Callable[[str], str]) -> Tuple[str, List[str]]:
    """wifi edit's menu over a wifi.conf's <text>: the networks, numbered with their state,
    then a choice, again until save or quit: a number (that network on, off or delete), a (add
    one: its name, open or not, its password; a listed name gets the new password, on), s
    (save), q (quit). The new text and what changed, one line each; quit: <text> and none.
    <ask>: one answer from the person; <secret>: a password, not echoed."""
    lines = text.split("\n")
    said: List[str] = []
    while True:
        nets = [i for i, line in enumerate(lines) if network_name(line)]
        out("networks, most preferred first:" if nets else "networks: none")
        for n, i in enumerate(nets, 1):
            out(f"  {n}. {network_name(lines[i])}  ({'off' if lines[i].startswith(OFF_MARK) else 'on'})")
        pick = "a number to change one, " if nets else ""
        a = ask(f"{pick}a: add, s: save, q: quit without saving: ").strip().lower()
        if a == "q":
            return text, []
        if a == "s":
            return "\n".join(lines), said
        if a == "a":
            name = ask("  network name (Enter: never mind): ").strip()
            if not name:
                continue
            pw = "" if ask(f"  is '{name}' open, no password? [y/N] ").strip() in ("y", "Y", "yes") else secret(
                f"  password for '{name}': ")
            problem = network_problem(name, pw)
            if problem:
                out(f"  {problem}: not added")
                continue
            same = [i for i in nets if network_name(lines[i]) == name]
            if same:
                lines[same[0]] = f"{name}::{pw}"
                said.append(f"'{name}': new password, on")
            else:
                at = nets[-1] + 1 if nets else len(lines) - (lines[-1] == "")
                lines.insert(at, f"{name}::{pw}")
                said.append(f"'{name}': added, on, last in the list")
            continue
        if not (a.isdigit() and 1 <= int(a) <= len(nets)):
            out(f"  {'a number, ' if nets else ''}a, s or q")
            continue
        i = nets[int(a) - 1]
        net, off = network_name(lines[i]), lines[i].startswith(OFF_MARK)
        b = ask(f"  {net} ({'off' if off else 'on'}): on, off, delete, or Enter to leave it: ").strip().lower()
        if b == "delete":
            del lines[i]
            said.append(f"'{net}': deleted (from the list and, at the sync, the box)")
        elif b in ("on", "off") and (b == "off") != off:
            lines[i] = (OFF_MARK + lines[i]) if b == "off" else lines[i][1:]
            said.append(f"'{net}': {b}")
        elif b not in ("", "on", "off"):
            out("  on, off, delete or Enter: left as it is")


def cmd_wifi_edit(box: Box) -> None:
    """wifi edit: edit_list on the box's wifi.conf, at the terminal; what changes is shown,
    then two questions (WRT_YES/TPK_YES answer neither): write the file? sync the box now?"""
    file = home.appliance_wifi(box.box_name())
    if not have_tty():
        die(f"{prog()} wifi edit asks questions: run it at a terminal (else wifi add, wifi on|off <name>)")
    if not os.path.exists(file):
        die(f"no Wi-Fi list for {box.box_name()} ({shown(file)}): {prog()} new {box.box_name()} --wifi makes it")
    read_list(file, "")                                  # checked first: a bad line stops before any question
    with open(file, encoding="utf-8") as f:
        text = f.read()
    import getpass
    new, said = edit_list(text, tty_line, getpass.getpass)
    if not said:
        log(f"nothing to save; {shown(file)} and {box.box_name()} are as they were")
        return
    out("changes:\n" + "".join(f"  {x}\n" for x in said), )
    if box.dry:
        log(f"[dry-run] would write {shown(file)}, then wifi sync")
        return
    if not ask_yes(f"Write {shown(file)}?"):
        die(f"stopped; {shown(file)} and the {box.box_kind()} are as they were")
    replace_file(file, new)
    log(f"wrote {shown(file)}")
    if not any(network_name(line) for line in new.split("\n")):
        log(f"no networks left in it: a sync would be refused ({prog()} wifi remove all takes every one "
            f"off the {box.box_kind()})")
        return
    if ask_yes(f"Sync {box.box_name()}'s Wi-Fi now?"):
        cmd_wifi(box, ["sync"])
    else:
        log(f"{box.box_name()} is as it was until {prog()} wifi sync")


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
        names = [a for a in args[1:] if a != OPEN_FLAG]
        if len(names) != 1:
            die(f"{prog()} wifi add <network name> [{OPEN_FLAG}] (the password: asked for, or on stdin)")
        box.extra["WIFI_SSID"] = names[0]
        if not box.dry:
            box.extra["WIFI_PSK"] = wifi_password(names[0], OPEN_FLAG in args)
        box.extra["WIFI_CAPTIVE"] = wifi_captive(home.appliance_wifi(box.box_name()))
        confirm_takeover(box)
        box.must(box.box_step("wifi-add")[0])
        box.extra["WIFI_PSK"] = box.extra["WIFI_CAPTIVE"] = ""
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
