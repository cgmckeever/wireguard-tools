"""wgt-ctl: run your WireGuard servers (the ones listed in ~/wg-tunnels/fleet/servers/) from
this machine.

Run it with no arguments at a terminal for a menu (wgt-ctl menu opens it by name;
WGT_NO_MENU=1 keeps the no-argument run out of it). Or give the server (a name, its number
in the list, or all) and what to do; leave the server out and it asks.

Everyday
  wgt-ctl SERVER summary                at a glance: the server, its clients and jumps
  wgt-ctl SERVER client list            each config, and when it last connected (--watch: live)
  wgt-ctl SERVER status | test          everything running / all checks, PASS or FAIL
  wgt-ctl SERVER history                recent changes, and who made them

Clients (a device's configs: one per way out, with and without WARP)
  wgt-ctl SERVER client add <device>    a new device's configs (--exit host: this server only;
                                        --exit <jump>: out through that jump)
  wgt-ctl SERVER client show <config> --qr   a config as a QR code, for the WireGuard app
  wgt-ctl SERVER client disable|enable|rotate|remove <config>   turn off, back on, new keys, remove
  wgt-ctl SERVER sync                   copy its configs to ~/wg-tunnels/devices/<device>/config/

Jumps (other servers or VPNs it can send clients out through)
  wgt-ctl SERVER jump list | test       its jumps / test each
  wgt-ctl SERVER jump-add [n|all]       push a jump file from ~/wg-tunnels/fleet/servers/SERVER/carriers/

The server
  wgt-ctl SERVER backup                 back it up; the archive is fetched to fleet/servers/SERVER/backups/
  wgt-ctl SERVER pull                   get the latest wireguard-tools (then setup applies it)
  wgt-ctl SERVER log                    follow its log (Ctrl-C stops)
  wgt-ctl SERVER ssh [command]          a shell on it, or one command
  wgt-ctl SERVER branch <b>             switch its checkout to another branch
  wgt-ctl SERVER number [<n>]           its number: its devices' network is 10.9.<n>.0/24 (kept
                                        in ~/wg-tunnels/fleet/server-list.json)
  wgt-ctl SERVER <wgt command>          run it there, any but gateway (tpk-ctl's; backup and number
                                        are the ones above); the commands: README.md, "Server management"

Every server
  wgt-ctl list                          each server's number and commit (asks each)
  wgt-ctl summary                       every server at a glance
  wgt-ctl clients                       every config on every server
  wgt-ctl devices                       each device's static address, and what doesn't line up
  wgt-ctl devices sync | fix <device> <n> | forget <device>   give numbers / set one / drop one
  wgt-ctl all <command>                 a command on each server in turn (pull, backup, sync,
                                        branch, or any wgt command but number, and nothing that
                                        follows or watches)
  wgt-ctl all device rename <device> <new> [--force]   rename a device on every server

Set up, move, take down
  wgt-ctl init [--address A] [--name N] [--user U] [--branch B] [-- setup flags]
                                        set up a new server (or adopt one already running these tools)
  wgt-ctl SERVER move [--to ADDRESS] [--user U] [--branch B] [--yes] [-- setup flags]
                                        rebuild it from its own backup, on a new machine or in place
  wgt-ctl SERVER forget [--yes]         drop it from the list (the server itself is untouched)
  wgt-ctl SERVER remove [--yes]         take wireguard-tools off it, then forget it

Notes
  Everything private lives in ~/wg-tunnels ($WG_CONFIG_HOME, shared with wireguard-tunnels),
  none of it in this checkout: fleet/servers/<server>/login is the list ("user@host
  [/checkout/dir]"), with its backups/ and carriers/ (jump files, a "# jump: <code> <provider> <place>"
  line naming each), and fleet/device-list.json each device's static number. A server's
  configs are copied to devices/<device>/config/ after each change (the server's copy wins;
  a file that isn't a copy is never overwritten).
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple

from ..errors import WgtError
from . import fleet_cmds, jumpfiles, menu, newserver, rebuild, remote, tunnels
from .remote import Server, out, q


def cmd_summary() -> int:
    """`wgt summary` from every server, one block each, fetched in parallel
    and shown in list order. 1 if any server couldn't answer."""
    def fetch(s: Server) -> Tuple[int, str]:
        return remote.ssh(s.target, f"{s.wgt} summary 2>&1", batch=True, capture=True)

    todo = remote.listed()
    with ThreadPoolExecutor(max_workers=len(todo)) as pool:
        answers = list(pool.map(fetch, todo))
    rc = 0
    for s, (code, text) in zip(todo, answers):
        print("")
        if code == 0 and text.strip():
            print(text.rstrip("\n"))
            continue
        rc = 1
        last = text.strip().splitlines()[-1] if text.strip() else f"failed (exit {code})"
        why = "unreachable" if code == 255 else last
        print(f"{s.name}  ({s.target})")
        print(f"    {why}")
    print("")
    return rc


def do_pull(s: Server, args: List[str]) -> int:
    """git pull its checkout (fast-forward only). A pull changes no running
    config; when rendering changed (tools/render-diff.sh shows it), run setup."""
    remote.no_args("pull", args)
    d = shlex.quote(s.dir)
    # --ff-only: a checkout with local commits or edits stops with git's message
    # instead of merging on a production server.
    return remote.ssh(s.target, f"git -C {d} pull --ff-only -q && git -C {d} log --oneline -1 | sed 's/^/    /'")[0]


def do_branch(s: Server, args: List[str]) -> int:
    """Switch its checkout to <branch>, then pull."""
    if len(args) != 1:
        raise WgtError("usage: wgt-ctl <server> branch <branch>")
    remote.check_branch(args[0])
    d = shlex.quote(s.dir)
    return remote.ssh(s.target, f"set -e; git -C {d} fetch -q; git -C {d} checkout -q {q(args[0])}; "
                         f"git -C {d} pull --ff-only -q; "
                         f"printf '    %s: ' \"$(git -C {d} rev-parse --abbrev-ref HEAD)\"; "
                         f"git -C {d} log --oneline -1")[0]


def do_ssh(s: Server, args: List[str]) -> int:
    """Log in (or run <args> there as a command)."""
    return subprocess.run(["ssh"] + remote.SSH_OPTS + [s.target] + ([" ".join(args)] if args else [])).returncode


CTL = {"pull": do_pull, "backup": rebuild.do_backup, "jump-add": jumpfiles.do_exit_add, "ssh": do_ssh,
       "branch": do_branch, "forget": rebuild.do_forget, "remove": rebuild.do_remove, "move": rebuild.do_move,
       "sync": tunnels.do_sync, "number": fleet_cmds.do_number}


ALL_OK = ("pull", "backup", "branch", "sync")   # ctl commands that take "all" (every wgt command does)


def on(sel: str, cmd: str, args: List[str]) -> int:
    """Run a command on the server <sel> ("": pick one), or on each for "all"."""
    if cmd not in CTL and cmd not in remote.WGT_COMMANDS:
        raise WgtError(f"unknown command: {cmd} (see: wgt-ctl help)")
    if cmd != "ssh":   # a shell on one server, run as typed: not passed through
        refuse_server_number(sel, args)
    return _on_all(cmd, args) if sel == "all" else _on_one(remote.find(sel) if sel else remote.pick(), cmd, args)


def refuse_server_number(sel: str, args: List[str]) -> None:
    """No --server-number through wgt-ctl, anywhere in a command's words (after `--`
    too, as move passes those to setup): passed to all, it would give every unnumbered
    server the same number, and the fleet file would record none of it. wgt-ctl numbers
    one server at a time, recorded (number, or init); wgt alone on a server still takes it."""
    if any(a == "--server-number" or a.startswith("--server-number=") for a in args):
        server = sel if sel and sel != "all" else "<server>"
        raise WgtError(f"wgt-ctl doesn't pass --server-number on (the fleet file wouldn't record it): "
                       f"wgt-ctl {server} number [N]")


def _run(s: Server, cmd: str, args: List[str]) -> int:
    fn = CTL.get(cmd)
    if fn:
        return fn(s, args)
    rc = remote.do_wgt(s, [cmd] + args)
    if rc == 0:
        tunnels.after(s, cmd, args)
    return rc


def _on_one(s: Server, cmd: str, args: List[str]) -> int:
    new_number_for = ""
    if cmd == "client" and remote.subcommand(args)[0] == "add":   # flags may come first, as wgt reads them
        jumpfiles.offer_staged_exits(s, args)
        args, new_number_for = fleet_cmds.numbered_add(args)
    rc = _run(s, cmd, args)
    if rc != 0 and new_number_for:
        fleet_cmds.forget_number(new_number_for)
    return rc


def _on_all(cmd: str, args: List[str]) -> int:
    """Each server in turn: one failing doesn't stop the rest. The status is the
    first failure's, or 0."""
    if cmd in CTL and cmd not in ALL_OK:
        raise WgtError(f"'{cmd}' takes one server, not all")
    remote.listed()
    sub, rest = remote.subcommand(args)   # flags may come first, as wgt reads them
    if cmd in ("client", "device") and sub == "rename":
        return fleet_cmds.rename_everywhere(rest)
    new_number_for = ""
    if cmd == "client" and sub == "add":
        args, new_number_for = fleet_cmds.numbered_add(args)
    if cmd in ("log", "history", "client") and {"--step", "--follow", "-f", "--watch", "--alert"} & set(args):
        raise WgtError(f"{cmd}: --step, --follow, --watch and --alert take one server, not all")
    if cmd == "log" and "--no-follow" not in args:
        args = args + ["--no-follow"]   # following one server would block the rest
    results = []
    for s in remote.servers():
        out.log(s.name)
        try:
            results.append(_run(s, cmd, args))
        except (WgtError, OSError) as e:
            out.error(str(e))
            results.append(1)
        print("")
    if new_number_for and all(results):
        fleet_cmds.forget_number(new_number_for)
    return next((r for r in results if r), 0)


def main(argv: Optional[List[str]] = None) -> int:
    """wgt-ctl: the first word is a server (or all), a local command, or a
    command to run after picking a server. Returns the exit status."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ["menu"] and not menu.can_ask():
            raise WgtError("wgt-ctl menu needs a terminal to ask on (wgt-ctl help lists the commands)")
        if argv == ["menu"] or (not argv and menu.at_terminal()):
            from . import ctlmenu
            return ctlmenu.run(main)                  # a person at a terminal: the menu
        if not argv or argv[0] == "list":
            remote.cmd_list()
            return 0
        first, rest = argv[0], argv[1:]
        if first in ("help", "-h", "--help"):
            print(__doc__)
            return 0
        if first == "init":
            newserver.cmd_init(rest)
            return 0
        if first == "summary":
            return cmd_summary()
        if first == "clients":
            fleet_cmds.cmd_clients()
            return 0
        if first == "devices":
            return fleet_cmds.cmd_devices(rest)
        if first == "all" or first.isdigit() or any(s.name == first for s in remote.servers()):
            if not rest:
                raise WgtError(f"usage: wgt-ctl {first} <command> (see: wgt-ctl help)")
            return on(first, rest[0], rest[1:])
        if first == "" and rest:
            # An empty server word (an unset variable in a script) picks one, as no server does.
            return on("", rest[0], rest[1:])
        if first in CTL or first in remote.WGT_COMMANDS:
            # No server given: pick one, then run the command.
            return on("", first, rest)
        names = ", ".join(s.name for s in remote.servers()) or "none"
        raise WgtError(f"no server or command '{first}' (servers: {names}; "
                       "see: wgt-ctl help)")
    except (WgtError, OSError) as e:
        out.error(str(e))
        return 1
    except KeyboardInterrupt:
        out.error("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
