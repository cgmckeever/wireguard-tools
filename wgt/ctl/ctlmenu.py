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
        A("Add a device", lambda d, w: s + ["client", "add", d] + w.split(),
          [P("Device name, like iphone"),
           P("Ways out", _of("", "choose (it asks when the server has jumps)", "--exit host", "this server only"))]),
        A("Show a QR code",
          lambda c: s + ["client", "show", c, "--qr"], [cfg]),
        A("Turn a config off", lambda c: s + ["client", "disable", c], [cfg]),
        A("Turn a config on", lambda c: s + ["client", "enable", c], [cfg]),
        A("New keys for a config", lambda c: s + ["client", "rotate", c], [cfg]),
        A("Remove a config", lambda c: s + ["client", "remove", c], [cfg]),
    ] if one else []
    return [
        ("Everyday — summary, clients, status, checks, history", [
            A("Summary", lambda: s + ["summary"]),
            A("List clients", lambda: s + ["client", "list"]),
        ] + ([A("Watch clients live (q to quit)", lambda: s + ["client", "list", "--watch"])] if one else []) + [
            A("Show status", lambda: s + ["status"]),
            A("Run checks (pass/fail)", lambda: s + ["test"]),
            A("Show history", lambda: s + ["history"]),
        ]),
        ("Clients — " + ("add, QR code, on/off, new keys, remove, copy" if one else "copy to wg-tunnels"), clients + [
            A("Copy configs to wg-tunnels", lambda: s + ["sync"]),
        ]),
        ("Jumps — other servers its clients can exit through", [
            A("Show jumps", lambda: s + ["jump", "list"]),
            A("Test jumps", lambda: s + ["jump", "test"]),
        ] + ([A("Push a jump file from wg-tunnels", lambda: s + ["jump-add"])] if one else [])),
        ("Maintenance — backup, update" + (", log, shell" if one else ""), [
            A("Back up (saved to wg-tunnels)", lambda: s + ["backup"]),
            A("Update wireguard-tools (git pull)", lambda: s + ["pull"],
              confirm=f"Pull on {server}? Run its setup afterwards to apply it."),
        ] + ([
            A("Follow log live (Ctrl-C to stop)", lambda: s + ["log"]),
            A("Open a shell (exit to come back)", lambda: s + ["ssh"]),
        ] if one else [])),
        ("Rarely needed — branch" + (", rebuild, move, forget, remove" if one else ""), [
            A("Switch branch", lambda b: s + ["branch", b],
              [P("Branch, like main")]),
        ] + ([
            A("Rebuild in place from its backup", lambda: s + ["move"]),
            A("Move to a new machine",
              lambda a: s + ["move", "--to", a], [P("New machine's address")]),
            A("Forget (off the list; the server is untouched)", lambda: s + ["forget"]),
            A("Remove wireguard-tools from it, and forget it",
              lambda: s + ["remove"]),
        ] if one else [])),
        ("Every server — list, summary, clients, devices, add a server", [
            A("List servers", lambda: ["list"]),
            A("Summary of each", lambda: ["summary"]),
            A("All clients", lambda: ["clients"]),
            A("Device numbers, and what doesn't match", lambda: ["devices"]),
            A("Give devices their numbers", lambda: ["devices", "sync"]),
            A("Rename a device everywhere", lambda d, n: ["all", "device", "rename", d, n],
              [P("Device name now"), P("New name")]),
            A("Add a server (new, or already running these tools)",
              lambda: ["init"]),
        ]),
    ]


def run(main: Callable[[List[str]], int]) -> int:
    if not remote.servers():
        menu.out(remote.NO_SERVERS)
        return 0
    chosen = [""]

    def pick_server(leave: Tuple[str, str] = ("b", "back")) -> bool:
        ss = remote.servers()     # afresh: an action may have added (init) or forgotten one
        options = [(str(i), f"{x.name}  ({x.target})") for i, x in enumerate(ss, 1)]
        options += [("a", "all: every server, in turn"), leave]
        k = menu.choose(tty_line, "Which server?", options)
        if k == leave[0]:
            return False
        chosen[0] = "all" if k == "a" else ss[int(k) - 1].name
        return True

    if not pick_server(("q", "quit")):
        return 0

    def gone() -> bool:
        """The chosen server was forgotten or removed by an action: only what needs no server."""
        return chosen[0] != "all" and chosen[0] not in [x.name for x in remote.servers()]

    def title() -> str:
        if gone():
            return f"{PROG}: {chosen[0]} is no longer listed (s: another server)"
        return f"{PROG}: " + ("every server, in turn" if chosen[0] == "all" else chosen[0])

    def secs() -> List[menu.Section]:
        found = sections(chosen[0])
        return [s for s in found if s[0].startswith("Every server")] if gone() else found

    return menu.run(title, secs, main, PROG, tty_line, [("s", "another server", pick_server)])
