"""wrt-ctl's commands that change a router's tunnels (config, sync, add, remove), and new."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import List

from ..ctl import appliance, home
from ..ctl.applctl import (
    Stop,
    die,
    dry_run,
    log,
    out,
    shown,
    write_private,
)
from ..errors import WgtError
from . import rules
from .core import COMMANDS, EMPTY_FLAG, PROG, TEMPLATE, config_problem, description, device_configs, store
from .session import Wrt


class WrtCmds(Wrt):
    def cmd_config(self) -> None:
        """The names here are the ones a first sync gives; a router keeps the names it has."""
        out(f"router: {self.conf}")
        out(f"  {'SSH':<15} {self.ssh}")
        out(f"  {'wifi.conf':<15} {shown(self.wifi_file()) if self.extra['WANT_WIFI'] else '(none: ethernet only)'}")
        tunnels = self.tunnels()
        out(f"tunnels, from {shown(home.config_dir(self.name))}:")
        for name, f in tunnels:
            out(f"  {name:<16} {os.path.basename(f)}")
        if not tunnels:
            out(f"  none yet: {PROG} {self.name} add <server> (wgt-ctl makes a config for {self.name})")

    def cmd_sync(self, allow_empty: bool = False) -> None:
        have = self.router_tunnels()
        tunnels = self.tunnels(have)
        for _, f in tunnels:
            with open(f, encoding="utf-8") as c:
                text = c.read()
            if any(line.startswith("@@@ ") for line in text.splitlines()):
                die(f"{shown(f)} has a line starting '@@@ ', which wrt-ctl's message to the router uses")
            why = config_problem(text)
            if why:
                die(f"{shown(f)} won't do as a tunnel: {why}. Nothing was sent; the router's tunnels are as they were")
        if not tunnels and self.dry:
            die(f"no configs in {shown(home.config_dir(self.name))} (a real sync would take any tunnels the "
                "router has off it)")
        folder = home.config_dir(self.name)
        if not tunnels and have:
            # Every tunnel would go, and with none the kill switch is held off: the LAN goes
            # straight out the uplink. Only on purpose: a folder that's missing (WG_CONFIG_HOME
            # pointed elsewhere?) never; an empty one with --allow-empty (WRT_YES doesn't).
            them = ", ".join(sorted(set(have.values())))
            if not os.path.isdir(folder):
                die(f"{shown(folder)} doesn't exist (is WG_CONFIG_HOME right?), but {self.name} has tunnels ({them}): "
                    "nothing was changed. To take them all off, make that folder empty and sync "
                    f"{EMPTY_FLAG}")
            if not allow_empty:
                die(f"{shown(folder)} has no configs, but {self.name} has tunnels ({them}): a sync would take them "
                    "all off, and with none its kill switch is held off (the LAN goes straight out the uplink). "
                    f"Nothing was changed; if that's what you want: {PROG} {self.name} sync {EMPTY_FLAG}")
            log(f"WARN: taking every tunnel off {self.name} ({them}): its kill switch is held off until one is back, "
                 "so the LAN goes straight out the uplink")
        elif not tunnels:
            # The rest is put in place all the same (the helper, services, page and firewall,
            # the kill switch as it was: off on a new router), so a box has it from the start.
            log(f"no configs in {shown(home.config_dir(self.name))} yet: installing WireGuard Routing "
                f"without tunnels ({PROG} {self.name} add <server> makes one)")
        self.install()
        payload, sent = [], []
        for name, f in tunnels:
            with open(f, encoding="utf-8") as c:
                text = f"{c.read().rstrip()}\n"
            payload.append(f"@@@ {name} {description(f)}\n{text}")
            sent.append((name, description(f), text))
        # Over ssh's stdin, never a command line (keys and all): the configs, the firewall's and
        # routing's rules, and the tunnels as uci sections.
        self.extra["TUNNELS"] = "".join(payload)
        self.extra["UCI_BATCH"] = rules.rules_batch(self.scripts)
        self.extra["TUNNEL_BATCH"] = rules.tunnel_batch(sent, self.scripts)
        self.must(self.run("sync")[0])
        self.extra["TUNNELS"] = self.extra["UCI_BATCH"] = self.extra["TUNNEL_BATCH"] = ""
        self.pucknet_run()               # the link between the boxes (wrt's two rules came with the batch)
        if not self.dry:
            appliance.note_code(self.name, "router", f"{PROG} sync", self.repo)

    def cmd_log(self, args: List[str]) -> None:
        """log [fetch]: the box's log (the one kept on flash, else memory's) into
        fleet/appliances/<router>/log/<router>.<stamp>.log, the newest LOG_KEEP kept.
        log tail: follow it live (logread -f), until Ctrl-C."""
        sub = args[0] if args else "fetch"
        if sub == "tail" and len(args) == 1:
            if self.dry:
                log(f"[dry-run] ssh {self.ssh} logread -l 30 -f")
                return
            sys.stdout.flush()
            flags = ["-t"] if sys.stdin.isatty() else []
            rc = subprocess.run(self.ssh_argv(*flags) + ["logread -l 30 -f"]).returncode
            if rc not in (0, 130):           # 130: Ctrl-C, how it ends
                self.must(rc)
            return
        if sub != "fetch" or len(args) > 1:
            die(f"{PROG} {self.name} log [fetch|tail]")
        if self.dry:
            log(f"[dry-run] on {self.ssh}: router.sh log-show, into {shown(home.appliance_log(self.name))}/")
            return
        rc, text = self.run("log-show", capture=True)
        self.must(rc)
        d = store(home.appliance_log, self.name)
        try:
            home.make_dir(d)
        except WgtError as e:
            raise Stop(1, f"{PROG}: {e}") from None
        f = os.path.join(d, f"{self.name}.{time.strftime('%Y%m%d-%H%M%S')}.log")
        write_private(f, text)
        lines = text.count("\n")
        log(f"{lines} lines from {self.name} in {shown(f)}")
        mine = sorted(n for n in os.listdir(d) if n.startswith(f"{self.name}.") and n.endswith(".log"))
        for old in mine[:-int(self.box["LOG_KEEP"])]:
            os.remove(os.path.join(d, old))
            log(f"removed {old} (LOG_KEEP={self.box['LOG_KEEP']})")

    def cmd_add(self, args: List[str]) -> None:
        """A config for the router on a wgt server, through wgt-ctl (which delivers it to the
        device's folder), then the router's tunnels again."""
        if not args:
            die(f"{PROG} {self.name} add <server> [<wgt client add options>], e.g. --exit chi-us")
        server, rest = args[0], args[1:]
        yes = ["--yes"] if os.environ.get("WRT_YES") == "1" else []
        self.must(self.wgt(server, "client", "add", self.name, *rest, "--no-qr", *yes))
        self.cmd_sync()

    def cmd_remove(self, args: List[str]) -> None:
        allow_empty = EMPTY_FLAG in args
        args = [a for a in args if a != EMPTY_FLAG]
        if len(args) != 2:
            die(f"{PROG} {self.name} remove <server> <config> [{EMPTY_FLAG}] (the config's name on that server, "
                f"as wgt-ctl <server> client lists it)")
        server, config = args
        # Asked before the server changes: removing the last one would empty the router, and
        # a sync stopped after the server's removal would leave the router on a dead config.
        left = [f for f in device_configs(self.name) if os.path.basename(f) != f"{server}.{config}.conf"]
        if not left and not allow_empty and self.router_tunnels():
            die(f"{server} {config} is {self.name}'s last config: with no tunnels its kill switch is held off "
                f"(the LAN goes straight out the uplink). Nothing was changed; if that's what you want: "
                f"{PROG} {self.name} remove {server} {config} {EMPTY_FLAG}")
        yes = ["--yes"] if os.environ.get("WRT_YES") == "1" else []
        self.must(self.wgt(server, "client", "remove", config, *yes))
        self.cmd_sync(allow_empty)



def cmd_new(args: List[str], repo: str) -> None:
    rest = [a for a in args if a != "--wifi"]
    if not rest:
        die(f"{PROG} new <router> [<address>] [--wifi] (the router's device name in ~/wg-tunnels/devices/)")
    name, address = rest[0], (rest[1] if len(rest) > 1 else "<address>")
    if not home.box_name_ok(name):
        die(f"a router's name is its device name: a-z, 0-9 and -, starting with a letter (got: {name})")
    if name in COMMANDS or name in ("help", "list", "menu"):
        die(f"'{name}' is one of {PROG}'s commands: name the router something else")
    d = store(home.router_dir, name)
    f = os.path.join(d, "router.conf")
    if os.path.exists(f):
        die(f"{shown(f)} already exists")
    if dry_run():
        log(f"[dry-run] would make {shown(f)}" + (" and its wifi.conf" if "--wifi" in args else ""))
        return
    try:
        home.make_dir(d)
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None
    write_private(f, TEMPLATE.format(address=address))
    log(f"made {shown(f)}" + (": fill in SSH" if address == "<address>" else ""))
    w = store(home.appliance_wifi, name)
    if "--wifi" in args and not os.path.exists(w):
        with open(home.wifi_example(repo), encoding="utf-8") as example:
            write_private(w, example.read())
        log(f"made {shown(w)}: one name::password per line, most preferred first")
    if not device_configs(name):
        log(f"no configs in {shown(home.config_dir(name))} yet: {PROG} {name} add <server> makes one")
    log(f"then: {PROG} {name} check, init, sync")


