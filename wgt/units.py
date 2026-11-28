"""systemd units: wg-quick interfaces, the watchdog timers, the firewall (ufw)."""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING, Iterable, List, Tuple

from . import live, ops, render, store
from .const import REPO_DIR, WATCHDOGS, Watchdog, watchdog

if TYPE_CHECKING:
    from .ctx import Ctx


def checkout_wgt() -> str:
    """This checkout's bin/wgt."""
    return os.path.join(REPO_DIR, "bin", "wgt")


def wgt_command(ctx: Ctx) -> str:
    """How systemd (and restore) run this tool: the <sbin>/wgt link setup
    makes, or this checkout's bin/wgt."""
    link = ctx.paths.wgt_link
    return link if os.path.exists(link) else checkout_wgt()


def agree_restart(ctx: Ctx, ifc: str, what: str = "") -> None:
    """Announce (<what>, or the plain step) and ask for a restart of <ifc> to load a new
    config. Asked before the config is written: a no then leaves the file as the interface
    runs it, where after the write a re-run would find it unchanged and never restart."""
    unit = f"wg-quick@{ifc}"
    ctx.runner.step(what or f"Restart {unit} to apply its new config",
                    f"restore the .bak in {ctx.paths.change_dir}, then systemctl restart {unit}")
    ops.confirm(ctx, f"Restart {ifc} now?")


def restart_due(ctx: Ctx, ifc: str, path: str, content: str) -> bool:
    """<ifc> is up and writing <content> to its config <path> changes its settings. Up
    with no config there, what it runs is unknown: loading this one is a restart too
    (asked after the write, a no would leave a re-run nothing to compare, and no restart)."""
    if not live.if_exists(ctx.runner, ifc):
        return False
    current = ctx.files.read(path)
    return current is None or store.entries(current) != store.entries(content)


def start_unit(ctx: Ctx, ifc: str, changed: bool, ask: bool = True, agreed: bool = False) -> None:
    """Enable an interface's wg-quick unit for boot and make it match its config.
    Not <ask>: it was stopped a moment ago with permission, so bring it straight
    back (whoever would answer may be connected through it). <agreed>: a restart
    for a changed config was already asked (agree_restart, before the write)."""
    r, unit = ctx.runner, f"wg-quick@{ifc}"
    enabled = False
    if not live.if_exists(r, ifc):
        r.step(f"Bring up {ifc} ({unit}, enabled at boot)", f"systemctl disable --now {unit}")
        if ask:
            ops.confirm(ctx, f"Bring up {ifc} now?", default_yes=True)   # the setup is useless without it
        # Restart, not enable --now: a wg-quick unit stays "active" with its link gone
        # (wg-quick down by hand), and a start would then do nothing. Up first: a failed
        # enable (a broken symlink, /etc full) must not leave every client offline.
        r.run(["systemctl", "restart", unit])
        if not r.attempt(["systemctl", "enable", unit]):
            ctx.out.warn(f"{unit} is up, but couldn't be enabled at boot: systemctl enable {unit}")
        enabled = True
    elif changed:
        if not agreed:
            agree_restart(ctx, ifc)
        if live.unit_active(r, unit):
            r.run(["systemctl", "restart", unit])
        else:
            r.run(["wg-quick", "down", ifc])
            r.run(["systemctl", "restart", unit])          # up first, as above
            if not r.attempt(["systemctl", "enable", unit]):
                ctx.out.warn(f"{unit} is up, but couldn't be enabled at boot: systemctl enable {unit}")
            enabled = True
    else:
        ctx.out.info(f"{ifc} is up and unchanged")
        if not live.unit_active(r, unit):
            ctx.out.warn(f"{ifc} is up but not via {unit} (started by hand?)")
    if not enabled and not live.unit_enabled(r, unit):
        r.run(["systemctl", "enable", unit])


def write_timer(ctx: Ctx, name: str, what: str, service: str, timer: str) -> None:
    """Install a watchdog's service and timer and keep the timer enabled and on."""
    changed = False
    for path, content in ((ctx.paths.unit_file(f"{name}.service"), service),
                          (ctx.paths.unit_file(f"{name}.timer"), timer)):
        changed |= ctx.files.write(path, 0o644, content)
    if changed:
        ctx.runner.run(["systemctl", "daemon-reload"])
    if not live.timer_on(ctx.runner, name):
        ctx.runner.step(f"Start the {what}", f"systemctl disable --now {name}.timer")
        ctx.runner.run(["systemctl", "enable", "--now", f"{name}.timer"])


def remove_timer(ctx: Ctx, name: str) -> None:
    """Stop a watchdog's timer and remove (or restore) its files."""
    ctx.runner.run(["systemctl", "disable", "--now", f"{name}.timer"], check=False)
    for path in (ctx.paths.unit_file(f"{name}.timer"), ctx.paths.unit_file(f"{name}.service")):
        ctx.files.restore_original(path, remove_new=True)


def _watchdog_units(ctx: Ctx, w: Watchdog) -> Tuple[str, str]:
    """A watchdog's service and timer, as text."""
    service = render.render_template("watchdog.service.tmpl", WHAT=w.service_what.format(warp_if=ctx.cfg.WARP_IF),
                                     COMMAND=f"{wgt_command(ctx)} watchdog {w.word}", TIMEOUT=str(w.timeout))
    timer = render.render_template("watchdog.timer.tmpl", WHAT=w.label, BOOT=str(w.boot), EVERY=str(w.every),
                                   ACCURACY=str(w.accuracy))
    return service, timer


def unit_files(ctx: Ctx) -> List[Tuple[str, str]]:
    """Every watchdog's (unit file, content), as setup writes them."""
    found: List[Tuple[str, str]] = []
    for w in WATCHDOGS:
        service, timer = _watchdog_units(ctx, w)
        found += [(ctx.paths.unit_file(f"{w.name}.service"), service), (ctx.paths.unit_file(f"{w.name}.timer"), timer)]
    return found


def write_watchdog(ctx: Ctx, name: str) -> None:
    """Install watchdog <name> and keep its timer on."""
    w = watchdog(name)
    write_timer(ctx, w.name, w.step_what.format(warp_if=ctx.cfg.WARP_IF), *_watchdog_units(ctx, w))


def ufw_recorded(ctx: Ctx) -> bool:
    """Setup opened ufw for us (state UFW=1): what it opened is ours to keep open, and to close."""
    return store.state_get(ctx.snap.state, "UFW") == "1"


def open_firewall(ctx: Ctx, outs: List[str], move_port: bool = False) -> None:
    """ufw (if active): allow the WireGuard port and wg0 -> every way out. <move_port>:
    setup, which starts wg0 on the new port, also closes every other port it opened
    (opened_ports); anyone else leaves them (after a setup that stopped, wg0 may still
    listen on one)."""
    st = ctx.runner.query(["ufw", "status"])
    if "Status: active" not in st:
        ctx.out.info(f"ufw not active; {ctx.cfg.WG_IF}'s PostUp opens udp/{ctx.cfg.WG_PORT} in iptables INPUT")
        return
    wg, port = ctx.cfg.WG_IF, ctx.cfg.WG_PORT
    before = opened_ports(ctx)
    # A port ufw already allows that isn't ours (another tool's, a tunnel-puck link's) is
    # left as it is: neither taken over (its comment kept) nor, later, closed as ours.
    theirs = port not in before and _ufw_allows(st, port)
    old = [p for p in before if p != port] if move_port else []
    closing = f" (closing the old {', '.join(p + '/udp' for p in old)})" if old else ""
    reopen = "".join(f"; ufw allow {p}/udp" for p in old)
    ctx.runner.step(f"Open ufw: allow {port}/udp{closing} and routing {wg} -> {' '.join(outs)}",
                    f"ufw delete allow {port}/udp{reopen}; ufw route delete allow in on {wg} out on <each>")
    # Recorded before opened: wherever this stops, the record covers what's open.
    _record_ports(ctx, before + ([] if theirs else [port]))
    if not ufw_recorded(ctx):
        ops.state_set(ctx, "UFW", "1")
    if theirs:
        ctx.out.info(f"ufw already allows {port}/udp (not wireguard-tools' rule): left as it is")
    else:
        ctx.runner.run(["ufw", "allow", f"{port}/udp", "comment", "wireguard-tools"])
    # Only a port ufw closed leaves the record: one it didn't is still open.
    closed = [p for p in old if ctx.runner.run(["ufw", "delete", "allow", f"{p}/udp"], check=False)[0] == 0]
    for o in outs:
        ctx.runner.run(["ufw", "route", "allow", "in", "on", wg, "out", "on", o, "comment", "wireguard-tools"])
    if closed:
        _record_ports(ctx, [p for p in before + ([] if theirs else [port]) if p not in closed])


def _ufw_allows(status: str, port: str) -> bool:
    """`ufw status` lists an allow rule for <port>/udp (or <port>, any protocol)."""
    for line in status.splitlines():
        f = line.split()
        if len(f) >= 2 and f[0] in (f"{port}/udp", port) and f[1] == "ALLOW":
            return True
    return False


def opened_ports(ctx: Ctx) -> List[str]:
    """The ports ufw may allow for us: UFW_PORTS, each recorded before it was opened,
    so after a stop anywhere it covers every one that's open; "none" when none is (wg0's
    port is another tool's rule). On a server set up before it was recorded, the saved
    WG_PORT."""
    if not ufw_recorded(ctx):
        return []
    recorded = store.state_get(ctx.snap.state, "UFW_PORTS").split()
    if recorded == [NO_PORTS]:
        return []
    saved = ctx.cfg.saved.get("WG_PORT", "")
    return recorded or ([saved] if saved else [])


def _in_order(ports: Iterable[str]) -> List[str]:
    """Each port once, in numeric order."""
    return sorted(set(ports), key=lambda p: (len(p), p))


NO_PORTS = "none"      # UFW_PORTS when no port open is ours (not unset: that's a server from before it)


def _record_ports(ctx: Ctx, ports: List[str]) -> None:
    value = " ".join(_in_order(ports)) or NO_PORTS
    if store.state_get(ctx.snap.state, "UFW_PORTS") != value:
        ops.state_set(ctx, "UFW_PORTS", value)


def remember_opened_ports(ctx: Ctx) -> None:
    """Before setup saves a new WG_PORT: on a server from before UFW_PORTS, record
    the port opened_ports falls back to (the saved WG_PORT), which saving replaces."""
    if not store.state_get(ctx.snap.state, "UFW_PORTS"):
        ports = opened_ports(ctx)
        if ports:
            _record_ports(ctx, ports)


def close_firewall(ctx: Ctx, outs: List[str], port: bool = False) -> List[str]:
    """Remove the ufw rules open_firewall added: routing wg0 -> each of <outs>,
    and with <port> the WireGuard ports too. Only if setup recorded opening
    them (state UFW=1); a rule already gone is fine. Returns the ports ufw
    didn't close (still open): as in open_firewall, only a port ufw closed
    leaves UFW_PORTS, so a later rollback or setup still closes the rest."""
    if not ufw_recorded(ctx):
        return []
    if not shutil.which("ufw"):   # gone, and its rules with it
        if port:
            ops.state_unset(ctx, "UFW_PORTS")
        return []
    left = []
    if port:
        # Recorded: those alone. Not (a server from before): the saved port, and wg0's.
        recorded = bool(store.state_get(ctx.snap.state, "UFW_PORTS"))
        for p in _in_order(opened_ports(ctx) + ([] if recorded else [ctx.cfg.WG_PORT])):
            if ctx.runner.run(["ufw", "delete", "allow", f"{p}/udp"], check=False)[0] != 0:
                left.append(p)
        if left:
            _record_ports(ctx, left)
        else:
            ops.state_unset(ctx, "UFW_PORTS")
    for o in outs:
        ctx.runner.run(["ufw", "route", "delete", "allow", "in", "on", ctx.cfg.WG_IF, "out", "on", o], check=False)
    return left
