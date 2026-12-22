"""tpk-ctl: tunnel-puck from your computer (bin/tpk-ctl). Each module holds one part:
core (messages, settings files, names), session (the run's state, loading and
checking settings), reach (getting to the puck and the gateways), gateway_cmds
and puck_cmds (the commands), status."""

from __future__ import annotations

import os
import sys
from typing import List, Optional

from ..ctl import home
from ..ctl import menu as ctl_menu
from ..errors import WgtError
from .core import PROG, Stop, die, dry_run, is_command, log, pucks, set_prog
from .puck_cmds import PuckCmds, cmd_new, cmd_ssh_install

USAGE = os.path.join(os.path.dirname(__file__), "usage.txt")   # what help prints


class Tpk(PuckCmds):
    """One run: Session (state, settings) -> Reach -> GatewayCmds -> Status -> PuckCmds."""


def usage() -> None:
    names = pucks()
    with open(USAGE, encoding="utf-8") as f:
        print(f.read(), end="")
    print(f"\nconfigured pucks: {' '.join(names) + ' ' if names else 'none yet (bin/tpk-ctl new)'}", flush=True)


def dispatch(t: Tpk, args: List[str]) -> int:
    first = args[0] if args else ""
    if first in ("", "-h", "--help", "help"):
        usage()
        return 0
    if first == "new":
        cmd_new(t, args[1:])
        return 0
    if first == "ssh-config" and args[1:2] == ["install"]:
        cmd_ssh_install(t)
        return 0
    # Which puck (and gateway): a first word that isn't a command, <puck> or <puck>.<gateway>; else ask.
    if not is_command(first):
        t.puck_name, _, t.gateway_pick = first.partition(".")
        args = args[1:]
    else:
        t.puck_name = t.ask_puck(first)
    t.load_puck()
    cmd, rest = (args[0], args[1:]) if args else ("", [])
    if cmd == "config":
        t.cmd_config()
    elif cmd == "ssh-config":
        t.cmd_ssh_config()
    elif cmd == "init":
        t.cmd_init()
    elif cmd == "update":
        t.pick_puck()
        t.cmd_update()
    elif cmd == "gateway":
        return t.cmd_gateway(rest)
    elif cmd in ("link", "exit", "mode"):
        t.one_gateway(cmd)
        t.pick_puck()
        {"link": t.cmd_link, "exit": t.cmd_exit}.get(cmd, lambda: t.cmd_mode(rest))()
    elif cmd == "client":
        t.one_gateway(cmd)
        t.cmd_client(rest)
    elif cmd in ("disable", "enable"):
        t.pick_puck()
        t.each_gateway(t.cmd_disable if cmd == "disable" else t.cmd_enable, *rest[:1])
    elif cmd == "status":
        t.pick_puck()
        if rest[:1] == ["--watch"]:
            t.status_watch(False, rest[1:])
        elif rest[:1] == ["--alert"]:
            t.status_watch(True, rest[1:])
        else:
            t.cmd_status()
    elif cmd == "check":
        t.pick_puck()
        return t.cmd_check()
    elif cmd == "port":
        t.pick_puck()
        t.cmd_port(rest)
    elif cmd == "lan":
        t.pick_puck()
        t.cmd_lan(rest)
    elif cmd == "pucknet":
        if rest[:1] not in (["revoke"], ["psk"], ["secret"]):    # those change the fleet file alone
            t.pick_puck()
        t.cmd_pucknet(rest)
    elif cmd == "wifi":
        t.pick_puck()
        t.cmd_wifi(rest)
    elif cmd == "ap":
        t.pick_puck()
        t.cmd_ap(rest)
    elif cmd == "https":
        t.pick_puck()
        t.cmd_https(rest)
    elif cmd == "dns":
        t.pick_puck()
        t.cmd_dns(rest)
    elif cmd == "test":
        t.pick_puck()
        return t.cmd_test()
    elif cmd == "ssh":
        t.pick_puck()
        t.cmd_ssh(rest)
    elif cmd in ("reboot", "shutdown"):
        t.pick_puck()
        t.cmd_power(cmd)
    elif cmd == "all":
        t.pick_puck()
        return t.cmd_all()
    elif cmd == "undo":
        if t.gateway_pick:
            die(f"undo takes the whole puck down; for one gateway: tpk-ctl {t.puck_name} gateway remove "
                f"{t.gateway_pick}")
        t.pick_puck()
        t.cmd_undo(rest[0] if rest else "")
    else:
        usage()
        return 2
    return 0


def main(argv: Optional[List[str]] = None, prog: str = "") -> int:
    """<prog>: how tpk-ctl was run (bin/tpk-ctl, as given): its checkout is the one
    whose wgt-ctl and tunnel-puck scripts it uses."""
    bin_dir = os.path.dirname(os.path.abspath(prog or sys.argv[0]))
    repo = os.path.dirname(bin_dir)
    t = Tpk(repo, os.path.join(repo, "appliances", "tunnel-puck", "scripts"))
    set_prog(PROG)
    try:
        for line in home.migrate_appliances(dry_run()):   # fleet/pucks/, fleet/openwrt/ -> fleet/appliances/, once
            log(line)
        args = sys.argv[1:] if argv is None else argv
        if args == ["menu"] and not ctl_menu.can_ask():
            die(f"menu needs a terminal to ask on ({PROG} help lists the commands)")
        if (not args or args == ["menu"]) and (args or ctl_menu.at_terminal()):
            from . import menu as tpk_menu
            return tpk_menu.run(lambda words: main(words, prog))   # a person at a terminal: the menu
        return dispatch(t, args)
    except Stop as e:
        sys.stdout.flush()
        if e.text:
            print(e.text, file=sys.stderr)
        return e.code
    except WgtError as e:
        sys.stdout.flush()
        print(f"{PROG}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
