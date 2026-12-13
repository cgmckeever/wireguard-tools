"""wgt-ctl's menu (menu.py): run with no arguments at a terminal. The server first (from the
store's list: nothing is asked of the servers to show it), or every server; then what to do,
in plain words. Picking a config asks that server for its list (client list --tsv), only
when an action needs one."""

from __future__ import annotations

from typing import Callable, List, Tuple

from .. import ui
from . import menu, remote
from .applctl import tty_line

PROG = "wgt-ctl"


def _configs(server: str) -> Callable[[], List[Tuple[str, str]]]:
    def found() -> List[Tuple[str, str]]:
        s = [x for x in remote.servers() if x.name == server]
        if not s:
            return []
        menu.out(f"(asking {server} for its configs)")
        rc, o = remote.ssh(s[0].target, f"{s[0].wgt} client list --tsv", batch=True, capture=True)
        if rc != 0:
            menu.out(f"{server} didn't answer (exit {rc})")
            return []
        rows = [ui.ClientRow.from_tsv(line) for line in o.splitlines() if line]
        return [(r.name, r.name) for r in rows]
    return found


def _of(*pairs: str) -> Callable[[], List[Tuple[str, str]]]:
    return lambda: [(pairs[i], pairs[i + 1]) for i in range(0, len(pairs), 2)]


def sections(server: str) -> List[menu.Section]:
    A, P = menu.Action, menu.Pick
    s = [server]
    one = server != "all"
    cfg = P("Which config?", _configs(server))
    clients = [
        A("Add a device: its configs (one per way out)", lambda d, w: s + ["client", "add", d] + w.split(),
          [P("The device's name (like iphone)"),
           P("Ways out:", _of("", "pick the ways out (it asks, when the server has jumps)",
                              "--exit host", "this server only (with and without WARP)"))]),
        A("Show a config as a QR code (to scan into the WireGuard app)",
          lambda c: s + ["client", "show", c, "--qr"], [cfg]),
        A("Turn a config off (it stays, it can't connect)", lambda c: s + ["client", "disable", c], [cfg]),
        A("Turn a config back on", lambda c: s + ["client", "enable", c], [cfg]),
        A("New keys for a config (the device needs the new one)", lambda c: s + ["client", "rotate", c], [cfg]),
        A("Remove a config", lambda c: s + ["client", "remove", c], [cfg]),
    ] if one else []
    return [
        ("Everyday — at a glance, clients, status, checks, history", [
            A("At a glance: the server, its clients and jumps", lambda: s + ["summary"]),
            A("Clients: each config and when it last connected", lambda: s + ["client", "list"]),
        ] + ([A("Watch the clients live (q quits)", lambda: s + ["client", "list", "--watch"])] if one else []) + [
            A("Everything running", lambda: s + ["status"]),
            A("All checks (PASS/FAIL)", lambda: s + ["test"]),
            A("Recent changes, and who made them", lambda: s + ["history"]),
        ]),
        ("Clients — " + ("add, QR, turn off/on, new keys, remove, copy" if one else "copy to wg-tunnels"), clients + [
            A("Copy its client configs to wg-tunnels", lambda: s + ["sync"]),
        ]),
        ("Jumps — other servers its clients can go out through", [
            A("Show its jumps", lambda: s + ["jump", "list"]),
            A("Test its jumps", lambda: s + ["jump", "test"]),
        ] + ([A("Push a jump file staged in wg-tunnels", lambda: s + ["jump-add"])] if one else [])),
        ("The server — backup, update" + (", log, shell" if one else ""), [
            A("Back it up (the archive is fetched to wg-tunnels)", lambda: s + ["backup"]),
            A("Get the latest wireguard-tools (git pull; setup applies it)", lambda: s + ["pull"],
              confirm=f"Pull on {server}? Run its setup afterwards to apply it."),
        ] + ([
            A("Follow its log (Ctrl-C stops)", lambda: s + ["log"]),
            A("A shell on it (exit to come back)", lambda: s + ["ssh"]),
        ] if one else [])),
        ("Rarely needed — branch" + (", rebuild, move, forget, remove" if one else ""), [
            A("Switch its checkout to another branch", lambda b: s + ["branch", b],
              [P("The branch (like main)")]),
        ] + ([
            A("Rebuild it in place from its own backup (asks you to type its name)", lambda: s + ["move"]),
            A("Move it to a new machine, from its backup (asks you to type its name)",
              lambda a: s + ["move", "--to", a], [P("The new machine's address")]),
            A("Forget it: off the server list, the server untouched (asks first)", lambda: s + ["forget"]),
            A("Remove wireguard-tools from it, then forget it (asks you to type its name)",
              lambda: s + ["remove"]),
        ] if one else [])),
        ("Every server — list, summaries, device numbers, rename, new server", [
            A("List the servers: each one's commit and number (asks each)", lambda: ["list"]),
            A("Every server at a glance", lambda: ["summary"]),
            A("Every client on every server", lambda: ["clients"]),
            A("Each device's static address, and what doesn't line up", lambda: ["devices"]),
            A("Give each device a static number (asks each server)", lambda: ["devices", "sync"]),
            A("Rename a device on every server", lambda d, n: ["all", "device", "rename", d, n],
              [P("The device's name now"), P("Its new name")]),
            A("Set up a new server, or adopt one already running these tools (asks for its address)",
              lambda: ["init"]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    ss = remote.servers()
    if not ss:
        menu.out(remote.NO_SERVERS)
        return 0
    names = [x.name for x in ss]
    chosen = [names[0]]

    def pick_server(leave: Tuple[str, str] = ("b", "back")) -> bool:
        options = [(str(i), f"{x.name}  ({x.target})") for i, x in enumerate(ss, 1)]
        options += [("a", "all: every server, in turn"), leave]
        k = menu.choose(tty_line, "Which server?", options)
        if k == leave[0]:
            return False
        chosen[0] = "all" if k == "a" else names[int(k) - 1]
        return True

    if not pick_server(("q", "quit")):
        return 0

    def title() -> str:
        return f"{PROG}: " + ("every server, in turn" if chosen[0] == "all" else chosen[0])

    return menu.run(title, lambda: sections(chosen[0]), main, PROG, tty_line, [("s", "another server", pick_server)])
