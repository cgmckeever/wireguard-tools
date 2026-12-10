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
from typing import Dict, List, Protocol, Tuple

from ..const import DEVICE_NETS, TPK_NETS
from . import home
from .applctl import (
    OPEN_FLAG,
    ask_yes,
    die,
    log,
    out,
    prog,
    read_list,
    read_settings,
    replace_file,
    result,
    shown,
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


def cmd_wifi(box: Box, args: List[str]) -> None:
    sub = args[0] if args else "list"
    if sub == "list" and len(args) <= 1:
        box.must(box.box_step("wifi-list")[0])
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
        box.extra["WIFI_SSID"] = args[1]
        box.must(box.box_step("wifi-remove")[0])
    else:
        die(f"{prog()} wifi [list] | add <name> [{OPEN_FLAG}] | remove <name>|all | sync")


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
