"""The watchdogs, run by systemd timers as `wgt watchdog warp` (every 30s),
`wgt watchdog exits` and `wgt watchdog devices` (every 10s). Each run is quick and changes only
what it must; what it does is logged to the journal (`wgt log`). The device watchdog also
keeps each config's newest handshake (clients.handshakes) for `client list`."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Callable, Dict, List, Optional

from . import devices, exits, live, ops, store, ui
from .const import (
    DEVICE_WATCHDOG,
    EXIT_HOLD,
    EXIT_IDLE,
    EXIT_WATCHDOG,
    RULES_RESTART_GAP,
    WARP_WATCHDOG,
    WATCHDOG_STALE,
)
from .errors import WgtError
from .system import journal, read_marker, write_private

if TYPE_CHECKING:
    from .ctx import Ctx


def log_event(ctx: Ctx, tag: str, msg: str) -> None:
    """Log a watchdog's action to the journal under its own tag."""
    journal(ctx.runner, tag, msg)


def run_warp(ctx: Ctx) -> None:
    """If the WARP tunnel has had no handshake for WATCHDOG_STALE seconds on two
    runs in a row, give it a new source port: Cloudflare sometimes stops
    answering one flow (seen after reboots), and a new port gets a handshake
    within seconds. Nothing restarts."""
    r, ifc = ctx.runner, ctx.cfg.WARP_IF
    marker = ctx.paths.warp_marker
    if not live.if_exists(r, ifc):
        ctx.files.remove_markers(marker)
        return
    if live.hs_recent(r, ifc, WATCHDOG_STALE, ctx.clock()):
        ctx.files.remove_markers(marker)
        return
    # Unhealthy: act on the second run in a row, so a just-started tunnel gets time.
    if not os.path.exists(marker):
        ctx.files.write_marker(marker)
        return
    old = live.listen_port(r, ifc)
    ctx.files.remove_markers(marker)
    if r.attempt(["wg", "set", ifc, "listen-port", "0"]):
        log_event(ctx, WARP_WATCHDOG, f"{ifc}: no handshake for over {WATCHDOG_STALE}s; moved from port {old} to "
                              f"{live.listen_port(r, ifc)}")


def run_exits(ctx: Ctx) -> None:
    """A jump is up only while one of its clients has handshaked within
    EXIT_IDLE seconds: brought up when one does (its WARP too only if an
    active client has WARP on), taken down when none has. A jump tunnel silent
    for WATCHDOG_STALE seconds is restarted; a WARP inside a healthy one gets a
    new source port, then a restart of the WARP alone. Skips the run while
    wireguard-tools is changing things (its lock), and a jump that is being
    checked (its hold file)."""
    if not ctx.snap.exits or not ops.try_lock(ctx):
        return
    try:
        _exits_pass(ctx)
    finally:
        ops.release_lock(ctx)


# What the exit watchdog does to one jump on a run.
UP, NEW_PORT, RESTART, RESTART_JUMP, DOWN = "up", "new port", "restart", "restart jump", "down"
WARP_DOWN = "warp down"


def decide(active: bool, px_up: bool, wx_up: bool, now: int, started_at: int, wx_last_hs: int,
           port_tried: bool, need_wx: bool = True, px_last_hs: Optional[int] = None) -> Optional[str]:
    """The exit watchdog's rule for one jump, from what it sees (None: leave it).

    - In use but not up (its WARP only counts if an active client needs it,
      <need_wx>: WARP-off clients use the jump tunnel alone): bring it up.
    - In use, up for over WATCHDOG_STALE, and the jump tunnel itself silent
      that long (<px_last_hs>; it keeps alive every 25s): restart the jump.
    - Its WARP needed but silent that long: first a new source port
      (Cloudflare sometimes drops one flow), then a restart of the WARP alone
      (the jump tunnel is fine, and may carry WARP-off clients).
    - In use, but by no client that needs its WARP, and the WARP up (left from a
      WARP-on client gone idle, or from before `jump routes`): stop the WARP alone.
    - Not in use but (partly) up: take it down."""
    if active:
        if not px_up or (need_wx and not wx_up):
            return UP
        settled = now - started_at > WATCHDOG_STALE
        if settled and px_last_hs is not None and now - px_last_hs > WATCHDOG_STALE:
            return RESTART_JUMP
        if not need_wx:
            return WARP_DOWN if wx_up else None
        if settled and now - wx_last_hs > WATCHDOG_STALE:
            return RESTART if port_tried else NEW_PORT
        return None
    return DOWN if px_up or wx_up else None


def _held(ctx: Ctx, code: str, now: int) -> bool:
    """`wgt jump add/test` is checking <code> (its hold file is under EXIT_HOLD old)."""
    try:
        return now - int(os.stat(ctx.paths.exit_hold(code)).st_mtime) < EXIT_HOLD
    except OSError:
        return False


def _exits_pass(ctx: Ctx) -> None:
    """One pass over the jumps. Uses r.attempt, not run: a timer job must get
    through every jump whatever fails, and logs what it did instead."""
    r = ctx.runner
    now = int(ctx.clock())
    if not live.if_exists(r, ctx.cfg.WG_IF):
        return   # no handshakes to read, not every client idle: wg0 may just be restarting
    # The saved ones too: right after wg0 restarts, every peer reads "never", and the
    # first pass would take down every jump with users on it.
    hs = live.last_handshakes(r, ctx.cfg.WG_IF, ctx.paths.handshake_db)
    for e in ctx.snap.exits:
        if _held(ctx, e.code, now):
            continue
        users = exits.active_clients(ctx.snap, e.code, hs, now)
        active = bool(users)
        need_wx = exits.warp_needed(ctx.snap, e.code, users)
        px_up, wx_up = live.if_exists(r, e.px), live.if_exists(r, e.wx)
        started_marker, port_marker = ctx.paths.exit_marker(e.code), ctx.paths.exit_port_marker(e.code)
        wx_last_hs = live.newest_hs(r, e.wx) if active and px_up and wx_up else 0
        px_last_hs = live.newest_hs(r, e.px) if active and px_up else None
        action = decide(active, px_up, wx_up, now, read_marker(started_marker), wx_last_hs, os.path.exists(port_marker),
                        need_wx, px_last_hs)
        if live.recent(wx_last_hs, WATCHDOG_STALE, now):
            ctx.files.remove_markers(port_marker)   # recovered: the next silent spell starts with a new port again
        _apply(ctx, e, action, _units_for(action, e, px_up, wx_up, need_wx), now)


def _units_for(action: Optional[str], e: store.Exit, px_up: bool, wx_up: bool, need_wx: bool) -> List[str]:
    """What <action> restarts. Only what must change: WARP-off clients ride the
    jump tunnel alone."""
    px_unit, wx_unit = e.units
    if action == UP:
        return [wx_unit] if px_up else ([px_unit, wx_unit] if need_wx else [px_unit])
    if action == RESTART_JUMP:
        return [px_unit, wx_unit] if need_wx else [px_unit]
    return [wx_unit]


def _apply(ctx: Ctx, e: store.Exit, action: Optional[str], units: List[str], now: int) -> None:
    """Do what decide() chose for one jump, and log it."""
    r = ctx.runner
    port_marker = ctx.paths.exit_port_marker(e.code)
    stale = f"no WARP handshake for over {WATCHDOG_STALE}s"
    say = lambda msg: log_event(ctx, EXIT_WATCHDOG, f"jump {e.code}: {msg}")   # noqa: E731
    if action == UP:
        # restart, not start: a unit can be "active" with its link gone.
        if r.attempt(["systemctl", "restart", *units]):
            exits.mark_started(ctx, e, now)
            say("a client is active; brought up")
        else:
            say("a client is active, but bringing it up failed")
    elif action == NEW_PORT:
        if r.attempt(["wg", "set", e.wx, "listen-port", "0"]):
            exits.mark_started(ctx, e, now)
            ctx.files.write_marker(port_marker)
            say(f"{stale}; new source port")
    elif action in (RESTART, RESTART_JUMP):
        ctx.files.remove_markers(port_marker)
        if r.attempt(["systemctl", "restart", *units]):
            exits.mark_started(ctx, e, now)
            say(f"{stale} after a new port; its WARP restarted" if action == RESTART
                else f"jump tunnel silent for over {WATCHDOG_STALE}s; restarted")
    elif action == WARP_DOWN:
        r.attempt(["systemctl", "stop", e.units[1]])
        if live.if_exists(r, e.wx):
            r.attempt(["ip", "link", "del", "dev", e.wx])
        ctx.files.remove_markers(port_marker)
        say("no active client needs its WARP; " + ("WARP stopped" if not live.if_exists(r, e.wx)
                                                     else "stopping its WARP failed"))
    elif action == DOWN:
        idle = f"no client handshake in the last {EXIT_IDLE}s"
        say(f"{idle}; taken down" if exits.down(ctx, e, check=False) else f"{idle}, but taking it down failed")


def run_devices(ctx: Ctx) -> None:
    """Point each device's static address at the config it's using, and put back wg0's
    rules if something removed them. Skips the run while wireguard-tools is changing
    things (its lock)."""
    if not ops.try_lock(ctx):
        return
    try:
        restore_wg0_rules(ctx)
        for msg in devices.sync(ctx):
            log_event(ctx, DEVICE_WATCHDOG, msg)
        save_handshakes(ctx)
    finally:
        ops.release_lock(ctx)


def save_handshakes(ctx: Ctx) -> None:
    """Each config's newest handshake into clients.handshakes, so `client list`
    still has it after wg0 reloads the peer. Only the clients there are now (a
    removed one's goes); written only when one is newer, so every ~2 minutes
    at most per active device, not every run."""
    path = ctx.paths.handshake_db
    saved = store.parse_handshakes(store.read_text(path))
    merged = live.last_handshakes(ctx.runner, ctx.cfg.WG_IF, path)
    keep = {c.pub: merged[c.pub] for c in ctx.snap.clients if merged.get(c.pub)}
    if keep != saved and not ctx.runner.dry_run:
        write_private(path, store.render_handshakes(keep))


def restore_wg0_rules(ctx: Ctx) -> None:
    """wg0 running without the rules and routes its PostUp put in (systemd-networkd
    removes them when it restarts, `ip rule flush`...): warp.* and jump configs would
    leave straight out, with no blackhole to stop them. Restart wg0 so PostUp puts them
    back; at most once in RULES_RESTART_GAP, so a rule that won't stay doesn't restart it
    every run (`wgt test` then shows what's missing)."""
    from .checks import Tests  # only on this path: the checks module is the biggest import
    unit = f"wg-quick@{ctx.cfg.WG_IF}"
    if not ops.is_set_up(ctx) or live.unit_state(ctx.runner, unit)[0] != "active":
        return   # not set up, or down or starting (its PostUp may be mid-way): nothing to compare
    missing = Tests(ctx).hooks_missing()
    if not missing:
        return
    now = int(ctx.clock())
    if now - read_marker(ctx.paths.rules_marker) < RULES_RESTART_GAP:
        return
    ctx.files.write_marker(ctx.paths.rules_marker, str(now))
    ok = ctx.runner.attempt(["systemctl", "restart", unit])
    log_event(ctx, DEVICE_WATCHDOG, f"{ctx.cfg.WG_IF} was running without its rules ({ui.first_few(missing, '; ')}); "
              + ("restarted it to put them back" if ok else "restarting it failed"))


def runs() -> Dict[str, Callable[[Ctx], None]]:
    """const.WATCHDOGS' words -> what each one does."""
    return {"warp": run_warp, "exits": run_exits, "devices": run_devices}


def cmd_watchdog(ctx: Ctx, words: List[str]) -> None:
    """wgt watchdog warp|exits|devices: one pass, run by the systemd timers."""
    run = runs().get(words[0] if words else "")
    if run is None:
        raise WgtError(f"usage: wgt watchdog {'|'.join(runs())} (run by the systemd timers)")
    run(ctx)
