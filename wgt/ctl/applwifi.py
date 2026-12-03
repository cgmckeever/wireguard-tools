"""The Wi-Fi, access-point and web-page commands both appliance tools run (tpk-ctl and
wrt-ctl: wifi, ap, https), one implementation. A tool hands over its box (Box): its name, what it is
(puck, router), how it runs one of the box's own steps (puck.sh or router.sh: wifi-list,
ap-sync, ...) with the values it sends (extra), and whether Travelmate takes the
stations over there. What the steps do on the box is openwrt-lib.sh's (or a Pi's
NetworkManager steps); this is the front: the lists read and checked, the password
asked for, the takeover asked about."""

from __future__ import annotations

import os
from typing import Dict, List, Protocol, Tuple

from . import home
from .applctl import OPEN_FLAG, ask_yes, die, prog, read_list, shown, wifi_captive, wifi_list_or_stop, wifi_password


class Box(Protocol):
    """What a tool gives these commands."""
    extra: Dict[str, str]                  # the values sent with a step (WIFI_LIST, AP_SSID, ...)
    dry: bool

    def box_name(self) -> str: ...
    def box_kind(self) -> str: ...         # "puck" or "router", in messages
    def box_step(self, step: str, capture: bool = False) -> Tuple[int, str]: ...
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
