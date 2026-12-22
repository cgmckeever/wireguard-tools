"""wrt-ctl: an OpenWrt router's WireGuard routing, from your computer (bin/wrt-ctl).

A router is a device in the store: its tunnels are the configs in
devices/<device>/config/ (wgt-ctl delivers them and keeps them current), and its own
settings are fleet/appliances/<device>/router/router.conf (how to reach it), and its Wi-Fi
the box's fleet/appliances/<device>/wifi.conf (name::password lines). wrt-ctl streams
appliances/routers/openwrt/scripts/router.sh (after the shared openwrt-lib.sh) to it over ssh, and
installs the wrt helper and LuCI's WireGuard
Routing page there."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import List, Optional

from ..ctl import appliance, applwifi, home, pucknet
from ..ctl import menu as ctl_menu
from ..ctl.applctl import Stop, ask_yes, die, dry_run, have_tty, log, out, pick_one, private_dir, set_prog, watch
from ..errors import WgtError
from .commands import WrtCmds, cmd_new
from .core import AS_ROOT, COMMANDS, EMPTY_FLAG, PROG, config_problem, fingerprint, routers, store, tunnel_names  # noqa: F401 (tests import them from here)
from .status import killswitch_words, status_text


def usage() -> str:
    return f"""{PROG}: send an OpenWrt router's LAN through your WireGuard servers.

Run it with no arguments at a terminal for a menu (or {PROG} menu). Or give the router
(leave it out when there's only one) and what to do:

Everyday
  {PROG} <router> status              the tunnels, the one in use, the kill switch, the uplink
  {PROG} <router> status --watch [<s>]   the same, redrawn every 5 seconds or <s> (Ctrl-C stops)
  {PROG} <router> use [<tunnel>]      send the LAN through that tunnel (none: no tunnel); no tunnel
                                    given: asks, from the router's own list
  {PROG} <router> killswitch on|off   on: the LAN only gets out through a tunnel; no word: which it is

Wi-Fi uplink, the networks it connects to (fleet/appliances/<router>/wifi.conf)
  {PROG} <router> wifi edit           the list: add, enable, disable, remove, then sync to the router
  {PROG} <router> wifi                its saved networks, and the uplink now
  {PROG} <router> wifi sync           push wifi.conf to the router as it is
  {PROG} <router> wifi add <name>     put one first in wifi.conf (asks for the password; --open:
                                    none), then push
  {PROG} <router> wifi on|off <name>  enable or disable one (off: kept, never joined), then push
  {PROG} <router> wifi remove <name>  off the router and out of wifi.conf (all: the router goes to
                                    ethernet only; wifi.conf keeps the list)

Wi-Fi hotspot, the network your devices join (fleet/appliances/<router>/ap.conf)
  {PROG} <router> ap                  its access points
  {PROG} <router> ap sync             push ap.conf to the router
  {PROG} <router> ap use <name>       switch to another of them

Tunnels (the device's configs in ~/wg-tunnels/devices/<router>/config/)
  {PROG} <router> config              the settings, and the tunnel each config makes
  {PROG} <router> add <server> [...]  a new config for the router on that server, then sync (more
                                    words go to client add there, like --exit chi-us)
  {PROG} <router> remove <server> <config>   remove that config on the server, then sync
  {PROG} <router> sync                the router's tunnels become the configs (and its helper,
                                    services and web page are put in place)

Settings
  {PROG} <router> settings            apply router.conf's settings (web page, Wi-Fi scanning,
                                    WireGuard watchdog, the log kept on flash)
  {PROG} <router> https [on|off]      the web page over HTTPS, or plain HTTP (quicker on a small
                                    box); no word: which it is
  {PROG} <router> port [lan|wan]      the ethernet port: the LAN or the uplink (wan on a one-port
                                    box asks first); no word: which it is
  {PROG} <router> port priority [high|low]   one port: as the uplink, behind Wi-Fi (low, the
                                    default: a backup, and the way to chain boxes) or ahead of it
  {PROG} <router> lan [<address>/<bits>]   its LAN address, or change it (asks first)

pucknet, the link to your other boxes when one is cabled into another (sync sets it up)
  {PROG} <router> pucknet             bring it up to date on the router
  {PROG} <router> pucknet join|host on|off   join through its uplink / let boxes cabled into its
                                    LAN join it
  {PROG} <router> pucknet revoke      retire its slot for good (a lost router)
  {PROG} <router> pucknet psk new     a new fleet PresharedKey (secret new: every key new)

Maintenance
  {PROG} <router> check               reads only: what's there, and what would clash
  {PROG} <router> log                 fetch its log into fleet/appliances/<router>/log/
  {PROG} <router> log tail            follow its log live (Ctrl-C stops)
  {PROG} <router> ssh [<command>]     a shell on it, or one command
  {PROG} <router> reboot              restart it

Set up, take down
  {PROG} new <router> [<address>] [--wifi]   its settings file (and a Wi-Fi list), to fill in
  {PROG} <router> init                hostname, packages, router.conf's settings
  {PROG} <router> undo                take wrt off it (tunnels, kill switch, web page; asks first);
                                    settings stay

Notes
  A full tunnel turns the kill switch on; a split one (only some networks) holds it off.
  sync and remove refuse to leave the router with no tunnels unless you add --allow-empty.

For scripts: WRT_ROUTER=<router> is the default when it asks (used as is with no terminal);
WRT_YES=1 answers yes (not wifi edit's question); WGT_NO_MENU=1: no arguments prints this
help, not the menu; WRT_DRY_RUN=1 shows what would run and changes nothing.
configured routers: {' '.join(routers()) or 'none yet (wrt-ctl new <router>)'}"""


def dispatch(args: List[str], repo: str) -> int:
    first = args[0] if args else ""
    if first in ("", "-h", "--help", "help"):
        out(usage())
        return 0
    if first == "new":
        cmd_new(args[1:], repo)
        return 0
    w = WrtCmds(repo)
    if first not in COMMANDS:
        w_name, args = first, args[1:]
    else:
        names = routers()
        if not names:
            die(f"no routers yet: {PROG} new <router> <address>")
        w_name = pick_one("router", names, os.environ.get("WRT_ROUTER", ""),
                          f"which router? {PROG} <router> {first}, or WRT_ROUTER=<router>")
    w.load(w_name)
    cmd, rest = (args[0], args[1:]) if args else ("", [])
    if cmd == "config":
        w.cmd_config()
    elif cmd == "check":
        rc = w.run("check")[0]
        if rc == 255:
            log(f"couldn't reach {w.name} ({w.ssh})")
            return rc
        w.clock_check()
        w.note_appliance()
        log("nothing on the router clashes with wrt" if rc == 0 else "fix each CLASH above first")
        return rc
    elif cmd == "init":
        if w.extra["WANT_WIFI"]:          # with no uplink yet, init joins its first network by itself
            w.extra["WIFI_LIST"] = applwifi.wifi_list(w)
        w.must(w.run("init")[0])
        if not w.dry:
            appliance.note_setup(w.name)
    elif cmd == "settings":
        if rest:
            die(f"{PROG} {w.name} settings (they're router.conf's: HTTPS, TRAVELMATE_PROACTIVE, WG_WATCHDOG, LOG_KB)")
        w.must(w.run("settings")[0])
    elif cmd == "log":
        w.cmd_log(rest)
    elif cmd == "sync":
        if [a for a in rest if a != EMPTY_FLAG]:
            die(f"{PROG} {w.name} sync [{EMPTY_FLAG}]")
        w.cmd_sync(EMPTY_FLAG in rest)
    elif cmd == "add":
        w.cmd_add(rest)
    elif cmd == "remove":
        w.cmd_remove(rest)
    elif cmd == "use":
        if not rest and not have_tty():
            die(f"{PROG} use <tunnel>|none (wrt-ctl {w.name} status lists them)")
        w.must(w.run("use", rest[0] if rest else w.pick_tunnel())[0])
    elif cmd == "killswitch" and not rest:
        rc, said = w.run("killswitch", capture=True)    # KILLSWITCH=, _SET=, _HELD= lines: put in words
        w.must(rc)
        keys = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
        print(f"kill switch: {killswitch_words(keys)}", flush=True)
    elif cmd == "killswitch":
        w.must(w.run("killswitch", *rest[:1])[0])
    elif cmd == "status":
        if rest[:1] == ["--watch"]:
            def draw() -> str:
                rc, text = w.run("status", capture=True)
                return status_text(text) + (f"\n(router.sh status exit {rc})" if rc else "")
            watch(draw, f"{PROG} {w.name} status", rest[1:])
            return 0
        if rest:
            die(f"{PROG} {w.name} status [--watch [seconds]]")
        rc, text = w.run("status", capture=True)
        out(status_text(text))
        w.must(rc)
    elif cmd == "wifi":
        applwifi.cmd_wifi(w, rest)
    elif cmd == "ap":
        applwifi.cmd_ap(w, rest)
    elif cmd == "https":
        applwifi.cmd_https(w, rest)
    elif cmd == "port":
        applwifi.cmd_port(w, rest)
    elif cmd == "lan":
        applwifi.cmd_lan(w, rest)
    elif cmd == "pucknet":
        pucknet.command(w.name, rest, PROG, w.pucknet_run, time.strftime("%Y-%m-%d"))
    elif cmd == "ssh":
        if w.dry:
            log(f"[dry-run] ssh {w.ssh} {' '.join(rest)}")
            return 0
        flags = ["-t"] if sys.stdin.isatty() else []
        w.must(subprocess.run(w.ssh_argv(*flags) + rest).returncode)
    elif cmd == "reboot":
        if w.dry:
            log(f"[dry-run] on {w.ssh}: reboot")
            return 0
        w.to(f"{AS_ROOT} reboot")
        log(f"{w.name} is rebooting")
    elif cmd == "undo":
        if not w.dry and os.environ.get("WRT_YES") != "1" and not ask_yes(
                f"Take wrt off {w.name}: its tunnels, zone, kill switch, services and page?"):
            die("stopped; nothing was changed")
        w.must(w.run("undo")[0])
        if not w.dry:
            appliance.forget_code(w.name, "router")
    else:
        out(usage())
        return 2
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(sys.argv[0])))
    set_prog(PROG)
    try:
        for line in home.migrate_appliances(dry_run()):   # fleet/pucks/, fleet/openwrt/ -> fleet/appliances/, once
            log(line)
        args = sys.argv[1:] if argv is None else argv
        if args == ["menu"] and not ctl_menu.can_ask():
            die(f"menu needs a terminal to ask on ({PROG} help lists the commands)")
        if (not args or args == ["menu"]) and (args or ctl_menu.at_terminal()):
            from . import menu as wrt_menu
            return wrt_menu.run(main)                     # a person at a terminal: the menu
        return dispatch(args, repo)
    except Stop as e:
        sys.stdout.flush()
        if e.text:
            print(e.text, file=sys.stderr)
        return e.code
    except WgtError as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


__all__ = ["main", "tunnel_names", "have_tty", "private_dir"]

