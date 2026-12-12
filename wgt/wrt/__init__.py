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
from typing import List, Optional

from ..ctl import applwifi, home
from ..ctl import menu as ctl_menu
from ..ctl.applctl import Stop, ask_yes, die, dry_run, have_tty, log, out, private_dir, set_prog, watch
from ..errors import WgtError
from .commands import WrtCmds, cmd_new
from .core import AS_ROOT, COMMANDS, EMPTY_FLAG, PROG, config_problem, fingerprint, routers, store, tunnel_names  # noqa: F401 (tests import them from here)
from .status import status_text


def usage() -> str:
    return f"""{PROG} new <router> [<address>] [--wifi]   its settings, fleet/appliances/<router>/router/
{PROG} [<router>] config                  the settings, and the tunnels the device's configs make
{PROG} [<router>] check                   on the router, reads only: what's there, and what would clash
{PROG} [<router>] init                    the hostname (its folder's name); the packages (WireGuard, Travelmate
                                          with a wifi.conf, LuCI's pages); the box's own settings (below)
{PROG} [<router>] settings                the box's own settings from router.conf, only: HTTPS, TRAVELMATE_PROACTIVE,
                                          WG_WATCHDOG (cron's watchdog, minutes), LOG_KB (the log kept on flash)
{PROG} [<router>] log [fetch|tail]        fetch: the box's log into fleet/appliances/<router>/log/ (the newest
                                          LOG_KEEP kept); tail: follow it live
{PROG} [<router>] sync [{EMPTY_FLAG}]     the device's configs become its tunnels (wr_*); the wrt helper, services, page
                                          ({EMPTY_FLAG}: none left is meant: every tunnel goes, kill switch held off)
{PROG} [<router>] add <server> [<wgt client add options>]   a config for the router on <server> (wgt-ctl), then sync
{PROG} [<router>] remove <server> <config> [{EMPTY_FLAG}]   remove that config on <server> (wgt-ctl), then sync
{PROG} [<router>] use <tunnel>|none        the LAN goes out through that tunnel (the others down, and
                                          any other WireGuard interface taking the default route);
                                          a full one turns the kill switch on, a split one holds it off
{PROG} [<router>] killswitch [on|off]      on: all traffic required through WireGuard
                                          off: traffic is not required through WireGuard
                                          (held off with no tunnels, or a split one in use; on comes back
                                          with the first, or a full one)
{PROG} [<router>] status [--watch [s]]   the tunnels (path, traffic), the one in use and up, the kill switch,
                                          the uplink, the web page's HTTPS; --watch: redrawn every 5s (or s)
{PROG} [<router>] wifi [list] | add <name> [--open] | remove <name>|all | on|off <name> | edit | sync
                                          its Wi-Fi, through Travelmate (off: saved, never joined;
                                          edit: wifi.conf and the router as one numbered list;
                                          push makes the router exactly that list;
                                          remove <name>: off the router and out of wifi.conf,
                                          all: the router only)
{PROG} [<router>] ap [list] | sync | use <name>   the Wi-Fi it broadcasts, from fleet/appliances/<router>/ap.conf
{PROG} [<router>] https [on|off]           the web page over HTTPS (on: HTTP sent there) or plain HTTP only
                                          (off, much quicker on a small router); none: which it is
{PROG} [<router>] port [wan|lan]           the ethernet port: one port, the LAN or the uplink (asks first);
                                          two, the wan port the uplink or a second LAN port; none: which
{PROG} [<router>] lan [<address>/<bits>]  its LAN's address (192.168.100.1/24: asks first; router.conf's SSH
                                          follows); none: what it is
{PROG} [<router>] ssh [<command>]          a shell (or a command) on the router
{PROG} [<router>] reboot                  restart it
{PROG} [<router>] undo                    take wrt off it (tunnels, zone, services, page); the settings stay

WRT_ROUTER=<router> is the default with several; WRT_YES=1 answers yes; WRT_DRY_RUN=1 shows what would run.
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
        if len(names) != 1:
            default = os.environ.get("WRT_ROUTER", "")
            if default not in names:
                die(f"which router? {PROG} <router> {first}, or WRT_ROUTER=<router> (one of: {' '.join(names)})"
                    if names else f"no routers yet: {PROG} new <router> <address>")
            names = [default]
        w_name = names[0]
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
        if not rest:
            die(f"{PROG} use <tunnel>|none (wrt-ctl {w.name} status lists them)")
        w.must(w.run("use", rest[0])[0])
    elif cmd == "killswitch":
        w.must(w.run("killswitch", *rest[:1])[0])
    elif cmd == "status":
        if rest[:1] == ["--watch"]:
            def draw() -> str:
                rc, text = w.run("status", capture=True)
                return status_text(text) + (f"\n(router.sh status exit {rc})" if rc else "")
            watch(draw, f"{PROG} {w.name} status", rest[1:])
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

