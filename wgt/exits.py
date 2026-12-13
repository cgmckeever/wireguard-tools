"""Jumps: clients named <code>.<name> leave through another WireGuard server
(a VPN provider's, e.g. Proton VPN, or your own), with its own WARP inside it
unless the client has WARP off (px-<code>, with wx-<code> inside). A jump is only up
while one of its clients is connected (`wgt watchdog exits` brings it up and
down); while it is down its clients are blocked, never sent out another way.

A routes-only jump (`wgt jump routes`, exits.routes) carries only some subnets
(a friend's home LAN, say) of its configs, which have WARP off; their internet
leaves from this server, and its WARP is never used."""

from __future__ import annotations

import contextlib
import dataclasses
import ipaddress
import os
import re
import shlex
import sys
import time
from typing import TYPE_CHECKING, Callable, Dict, Iterator, List, Optional, Tuple

from . import live, ops, render, results, rules, store, ui, units, warp
from .const import DEVICE_NETS, EXIT_IDLE, EXIT_MAX, EXIT_WARP_WAIT, EXIT_WATCHDOG, WATCHDOG_STALE, watchdog
from .errors import WgtError

if TYPE_CHECKING:
    from .ctx import Ctx


def is_up(ctx: Ctx, e: store.Exit) -> bool:
    """Both of an exit's tunnels are up."""
    return live.if_exists(ctx.runner, e.px) and live.if_exists(ctx.runner, e.wx)


def any_up(ctx: Ctx, e: store.Exit) -> bool:
    """Either of an exit's tunnels is up (a half-up exit still needs taking down)."""
    return live.if_exists(ctx.runner, e.px) or live.if_exists(ctx.runner, e.wx)


def active_clients(snap: store.Snapshot, code: str, handshakes: Dict[str, int], now: float) -> List[store.Client]:
    """The clients that keep exit <code> up: enabled, with a handshake within
    EXIT_IDLE seconds. The one rule for `jump list`, `jump test` and the watchdog."""
    return [c for c in snap.exit_clients(code)
            if not snap.is_disabled(c.name) and live.seen_within(handshakes, c.pub, EXIT_IDLE, now)]


def state(ctx: Ctx, e: store.Exit) -> str:
    """up (both tunnels), "up, no WARP" (the jump tunnel alone: only WARP-off
    clients active), "partly up" (its WARP alone: broken, the watchdog fixes
    it), or idle."""
    px, wx = live.if_exists(ctx.runner, e.px), live.if_exists(ctx.runner, e.wx)
    if px and wx:
        return "up"
    if px:
        return "up, no WARP"
    return "partly up" if wx else "idle"


def warp_needed(snap: store.Snapshot, code: str, users: List[store.Client]) -> bool:
    """One of <users> (jump <code>'s active configs) has WARP on, so the jump's WARP
    must run. Never for a routes-only jump: its configs have WARP off, and the far end
    may route nothing but its own subnets."""
    return not snap.exit_routes(code) and any(store.name_warp(c.name) for c in users)


def needs_wx(ctx: Ctx, e: store.Exit) -> bool:
    """An active client of <e> has WARP on (so the jump's WARP must run)."""
    hs = live.last_handshakes(ctx.runner, ctx.cfg.WG_IF, ctx.paths.handshake_db)
    return warp_needed(ctx.snap, e.code, active_clients(ctx.snap, e.code, hs, ctx.clock()))


def routes_text(routes: Tuple[str, ...]) -> str:
    """A jump's routes for people and scripts: comma-separated, or "none"."""
    return ",".join(routes) or "none"


def parse_routes_arg(ctx: Ctx, word: str) -> Tuple[str, ...]:
    """--routes / `jump routes`' CIDR[,CIDR...] ("none": no routes, a normal jump),
    checked against this server: a client address or a device's static one would
    never reach wg0 again."""
    if word == "none":
        return ()
    routes = store.parse_cidrs(word)
    why = route_clash(ctx.cfg.WG_SUBNET, routes)
    if why:
        raise WgtError(why)
    return routes


def route_clash(subnet: str, routes: Tuple[str, ...]) -> str:
    """Why <routes> can't be a routes-only jump's on a server with client <subnet>
    ("" if they can): they mustn't overlap it or the servers' device networks (static addresses)."""
    for route in routes:
        for other, what in ((subnet, "this server's client subnet"), (DEVICE_NETS, "the servers' device networks")):
            if ipaddress.ip_network(route).overlaps(ipaddress.ip_network(other)):
                return f"{route} overlaps {other}, {what}: a routes-only jump can't take it"
    return ""


def refuse_warp_configs(ctx: Ctx, code: str) -> None:
    """A routes-only jump has no WARP configs: their traffic would have no way out."""
    warped = [c.name for c in ctx.snap.exit_clients(code) if store.name_warp(c.name)]
    if warped:
        raise WgtError(f"jump '{code}' has configs with WARP on ({' '.join(warped)}): a routes-only jump's "
                       "configs have WARP off; remove them first (wgt client remove <config>)")


def active_count(ctx: Ctx, code: str) -> int:
    """How many of <code>'s clients are active right now."""
    hs = live.last_handshakes(ctx.runner, ctx.cfg.WG_IF, ctx.paths.handshake_db)
    return len(active_clients(ctx.snap, code, hs, ctx.clock()))


def print_list(ctx: Ctx) -> None:
    """The jumps table: code, name, up (and active clients) or idle,
    clients, the jump's endpoint."""
    out = ctx.out
    if not ctx.snap.exits:
        out.info("no jumps (add one: wgt jump add <code> <wg.conf>)")
        return
    names = {e.code: name_with_routes(ctx.snap, e) for e in ctx.snap.exits}
    # The name column as wide as its longest (place, provider and routes run long), so the rest line up.
    width = max(22, *(len(n) for n in names.values()))
    fmt = "{:<7} {:<" + str(width) + "} {:<24} {:<8} {}"
    out.info(fmt.format("CODE", "NAME", "STATE", "CLIENTS", "ENDPOINT"))
    for e in ctx.snap.exits:
        n = len(ctx.snap.exit_clients(e.code))
        st = state(ctx, e)
        st = f"{st} ({active_count(ctx, e.code)} active)" if st != "idle" else st
        ep = render.profile_endpoint(store.read_text(ctx.paths.px_conf(e.code)) or "")
        out.info(fmt.format(e.code, names[e.code], st, n, ep or "?"))


def name_with_routes(snap: store.Snapshot, e: store.Exit) -> str:
    """A jump's label, and a routes-only one's routes: "Pat's house (routes 10.20.30.0/24)"."""
    routes = snap.exit_routes(e.code)
    return f"{e.label} (routes {routes_text(routes)})" if routes else e.label


# --- configs, up and down ---

def write_confs(ctx: Ctx, e: store.Exit) -> List[str]:
    """Write an exit's two tunnel configs; the interfaces whose settings changed. Both
    are rendered first: one that can't be (its WARP's endpoint won't resolve) writes
    neither, so a re-run still finds the other changed and restarts it."""
    px, wx = ctx.paths.px_conf(e.code), ctx.paths.wx_conf(e.code)
    for path in (px, wx):
        ops.ensure_managed(ctx, path)
    wanted = [(e.px, px, jump_tunnel_conf(ctx, e))]
    profile = ctx.paths.wgcf_profile(ctx.paths.exit_wgcf_dir(e.code))
    if os.path.isfile(profile):
        wanted.append((e.wx, wx, warp.render_profile(ctx, profile, e)))
    return [ifc for ifc, path, text in wanted if ctx.files.write_config(path, 0o600, text)]


def jump_tunnel_conf(ctx: Ctx, e: store.Exit) -> str:
    """px-<code>.conf, from the jump's config as given."""
    return render.render_jump_conf(store.read_text(ctx.paths.jump_source(e.code)) or "", e)


def hold(ctx: Ctx, code: str) -> None:
    """Hold off the exit watchdog from <code> (EXIT_HOLD) while we check it."""
    ctx.files.write_marker(ctx.paths.exit_hold(code))


def unhold(ctx: Ctx, code: str) -> None:
    """Let the exit watchdog manage <code> again."""
    ctx.files.remove_markers(ctx.paths.exit_hold(code))


def up(ctx: Ctx, e: store.Exit) -> None:
    """Start an exit's tunnels, held from the watchdog until the caller is done.
    Restart, not start, as the watchdog does: a wg-quick unit stays "active" with its
    link gone, and start does nothing then. Only the ones not up: a running jump
    tunnel may carry WARP-off clients. A routes-only jump's WARP stays down: nothing uses it."""
    hold(ctx, e.code)
    down_units = units_running(ctx, e, running=False, only=tunnels_used(ctx, e))
    if down_units:
        ctx.runner.run(["systemctl", "restart", *down_units])


def down(ctx: Ctx, e: store.Exit, check: bool = True) -> bool:
    """Take an exit down completely and forget the watchdog's markers; True
    if both tunnels are gone. With check=False nothing raises (the watchdog
    must finish its run whatever happens)."""
    r = ctx.runner
    r.run(["systemctl", "stop", *reversed(e.units)], check=False)
    for ifc in (e.wx, e.px):
        if live.if_exists(r, ifc):
            r.run(["ip", "link", "del", "dev", ifc], check=check)
    ctx.files.remove_markers(ctx.paths.exit_marker(e.code), ctx.paths.exit_port_marker(e.code),
                             ctx.paths.exit_hold(e.code))
    return not any_up(ctx, e)


def tunnels_used(ctx: Ctx, e: store.Exit) -> List[str]:
    """The interfaces a jump up for its configs runs: both, or a routes-only jump's tunnel alone."""
    return [e.px] if ctx.snap.exit_routes(e.code) else [e.px, e.wx]


def wait_hs(ctx: Ctx, ifc: str, seconds: int = EXIT_WARP_WAIT) -> None:
    """Give a just-started WARP tunnel up to <seconds> for its first handshake (a jump's:
    EXIT_WARP_WAIT)."""
    for _ in range(seconds):
        if live.newest_hs(ctx.runner, ifc) > 0:
            return
        time.sleep(1)


def trace(ctx: Ctx, e: store.Exit, ifc: str = "") -> str:
    """"ip=... colo=... loc=... warp=..." through an exit's WARP, or through
    <ifc> (its jump tunnel: the plain path) ("" if no answer)."""
    return live.trace_summary(live.trace(ctx.runner, "--interface", ifc or e.wx))


def plain_check(ctx: Ctx, res: results.Results, e: store.Exit) -> None:
    """Traffic through the jump tunnel alone (what plain jump configs use)
    leaves from the jump, not through WARP."""
    tr = trace(ctx, e, e.px)
    if tr and not live.is_warp_trace(tr):
        res.result("PASS", f"jump {e.code}: plain traffic exits through the jump ({tr})")
    else:
        res.result("FAIL", f"jump {e.code}: no plain trace through {e.px} ({tr or 'no answer'})")


@contextlib.contextmanager
def probing(ctx: Ctx, e: store.Exit) -> Iterator[None]:
    """Have a jump up (and held from the watchdog) for a check, then leave it
    as it was: what this started is stopped again, but a jump tunnel that was
    already up (WARP-off clients on it) stays. Raises WgtError if it can't be
    brought up (and takes down what it started). Not with wg0 down: its WARP reaches
    the jump only by wg0's fwmark rule, and without it would pass straight out of
    this server (and a trace through it pass as the jump's).

    The lock (unless the caller holds it) only to bring it up and to put it back: the
    wait and the check can take a minute and more per jump, and the watchdogs skip
    every run while it's held. The hold file keeps the exit watchdog off this jump."""
    with ops.locked(ctx):
        if not ctx.snap.exit(e.code):
            raise WgtError(f"jump {e.code} was removed meanwhile")
        if not ops.wg_up(ctx):
            raise WgtError(f"{ctx.cfg.WG_IF} is down, and its routing through the jump with it")
        px_was, wx_was = live.if_exists(ctx.runner, e.px), live.if_exists(ctx.runner, e.wx)
        routes_only = bool(ctx.snap.exit_routes(e.code))
        hold(ctx, e.code)
        try:
            if not (px_was and (wx_was or routes_only)):
                up(ctx, e)
        except BaseException:
            _put_back(ctx, e, px_was, wx_was, routes_only)
            raise
    try:
        wait_hs(ctx, e.px if routes_only else e.wx)
        hold(ctx, e.code)    # afresh: the wait used some of EXIT_HOLD
        yield
    finally:
        with ops.locked(ctx):
            _put_back(ctx, e, px_was, wx_was, routes_only)


def _put_back(ctx: Ctx, e: store.Exit, px_was: bool, wx_was: bool, routes_only: bool) -> None:
    """After probing: stop what it started, and let the watchdog have the jump again."""
    if px_was and (wx_was or routes_only):
        unhold(ctx, e.code)
    elif px_was:
        ctx.runner.run(["systemctl", "stop", e.units[1]], check=False)
        if live.if_exists(ctx.runner, e.wx):
            ctx.runner.run(["ip", "link", "del", "dev", e.wx], check=False)
        unhold(ctx, e.code)
    else:
        down(ctx, e)


def probed(ctx: Ctx, res: results.Results, e: store.Exit, check: Callable[[], None], label: str = "") -> None:
    """Run <check> with the jump up (probing); one it can't bring up is a FAIL, under
    <label> (default "jump <code>:")."""
    try:
        with probing(ctx, e):
            check()
    except WgtError as err:
        res.result("FAIL", f"{label or f'jump {e.code}:'} could not bring it up ({err})")


def probe(ctx: Ctx, e: store.Exit) -> Tuple[bool, str]:
    """Does traffic pass through the exit's WARP? (ok, what the trace said). A
    routes-only jump: does its tunnel handshake? (its configs' internet never takes it)."""
    routes_only = bool(ctx.snap.exit_routes(e.code))
    try:
        with probing(ctx, e):
            if routes_only:
                ok = live.newest_hs(ctx.runner, e.px) > 0
                return ok, f"{e.px} {'handshakes' if ok else 'has no handshake yet'}"
            t = trace(ctx, e)
    except WgtError as err:
        t = f"could not bring it up: {err}"
        if routes_only:
            return False, t
    return live.is_warp_trace(t), t or "no answer"


def mark_started(ctx: Ctx, e: store.Exit, now: int) -> None:
    """<e>'s tunnels (re)started at <now>: the exit watchdog gives them WATCHDOG_STALE
    to handshake before it acts on their silence."""
    ctx.files.write_marker(ctx.paths.exit_marker(e.code), str(now))


def units_running(ctx: Ctx, e: store.Exit, running: bool = True, only: Optional[List[str]] = None) -> List[str]:
    """<e>'s wg-quick units whose interface is up (<running>), or isn't; of the
    interfaces in <only>, if given."""
    return [unit for unit, ifc in zip(e.units, (e.px, e.wx))
            if (only is None or ifc in only) and live.if_exists(ctx.runner, ifc) == running]


def sync(ctx: Ctx) -> None:
    """Setup re-run: re-render every exit's configs (MTU, IPv6 may have changed),
    restart the tunnels that are up and changed (a jump's WARP that's down stays
    down: only WARP-off clients may be on it; and they stay on a jump tunnel whose
    own config didn't change), and keep the watchdog on."""
    if not ctx.snap.exits:
        return
    convert_db(ctx)
    ctx.out.log("Jumps: " + " ".join(e.code for e in ctx.snap.exits))
    for e in ctx.snap.exits:
        try:
            changed = write_confs(ctx, e)
        except WgtError as err:   # one jump's (its WARP's endpoint, say) mustn't stop the rest
            ctx.out.warn(f"jump {e.code}: {err}; its configs are as they were (re-run setup)")
            continue
        running = units_running(ctx, e, only=changed)
        if not running:
            continue
        if ctx.runner.attempt(["systemctl", "restart", *running]):
            # A fresh start, as when the watchdog brings it up: not yet silent.
            mark_started(ctx, e, int(ctx.clock()))
            ctx.files.remove_markers(ctx.paths.exit_port_marker(e.code))
        else:
            ctx.out.warn(f"jump {e.code} didn't restart; the watchdog keeps trying (see: wgt log)")
    units.write_watchdog(ctx, EXIT_WATCHDOG)


def free_idx(ctx: Ctx) -> int:
    """The lowest exit index not in use (it picks the jump's tables and fwmark)."""
    used = {e.idx for e in ctx.snap.exits}
    for i in range(1, EXIT_MAX + 1):
        if i not in used:
            return i
    raise WgtError(f"at most {EXIT_MAX} jumps")


# --- commands ---

def cmd_list(ctx: Ctx, words: List[str]) -> None:
    """wgt jump list"""
    ops.no_more_words(words, "wgt jump list")
    print_list(ctx)


def pick_exit(ctx: Ctx, verb: str) -> str:
    """No code given: a numbered list of jumps to pick from (needs a terminal)."""
    if not ctx.snap.exits:
        raise WgtError("no jumps (add one: wgt jump add <code> <wg.conf>)")
    if not ui.have_tty() or ctx.args.yes:
        raise WgtError(f"usage: wgt jump {verb} <code>")
    try:
        i = ui.menu("", [f"{e.code:<7} {e.label}" for e in ctx.snap.exits], f"{verb.capitalize()} which jump?")
    except ValueError as err:
        if ctx.snap.exit(str(err)):
            return str(err)
        raise WgtError(f"no jump '{err}'") from None
    if i is None:
        raise WgtError("no jump chosen")
    return ctx.snap.exits[i].code


def cmd_add(ctx: Ctx, words: List[str]) -> None:
    """jump add <code> <wg.conf|->: import (or replace) a WireGuard
    config as jump <code>, give it its own WARP registration, wire its
    routing into wg0 live, and check it end to end."""
    usage = 'wgt jump add <code> <wg.conf|-> [--label "Paris, France"] [--provider Proton] [--routes CIDR[,CIDR...]]'
    if len(words) < 2:
        raise WgtError(f"usage: {usage}")
    ops.no_more_words(words[2:], usage)
    code, src = words[0], words[1]
    if not store.new_exit_code(code) and not (store.valid_exit_code(code) and ctx.snap.exit(code)):
        raise WgtError(f"jump code must be {store.EXIT_CODE_RULE}: '{code}'")
    # None: as they are (none for a new jump).
    routes = parse_routes_arg(ctx, ctx.args.routes) if ctx.args.routes else None
    raw = _read_jump(src)   # before the lock: "-" may wait on a terminal, and the watchdogs skip runs meanwhile
    ops.lock_unless_asking(ctx)
    existing = ctx.snap.exit(code)
    if routes:
        refuse_warp_configs(ctx, code)
    only = f", carrying only {routes_text(routes)}" if routes else ""
    place = (ctx.args.exit_label or (existing.place if existing else "") or render.peer_hint(raw) or code)
    place = store.one_line(place)   # one line in exits.db, whatever the file's comment holds
    provider = (ctx.args.exit_provider or (existing.provider if existing else "") or render.detect_provider(raw))
    label = store.jump_display(place, provider)
    if existing is None:
        idx = free_idx(ctx)
        ctx.runner.step(f"Add jump '{code}' ({label}): {render.profile_endpoint(raw)} -> its own WARP{only}",
                        f"wgt jump remove {code}")
    else:
        idx = existing.idx
        ctx.runner.step(f"Update jump '{code}' ({label}){only}",
                        f"wgt jump add {code} <the previous copy in "
                        f"{ctx.files.change_dir(ctx.paths.jump_source(code))}>")
    ops.confirm_then_lock(ctx, f"Set up jump {code}?", default_yes=True)
    convert_db(ctx)
    if not warp.install_wgcf(ctx):
        raise WgtError("wgcf is needed for the jump's WARP")
    if not ctx.runner.dry_run:
        os.makedirs(ctx.paths.exit_dir, mode=0o700, exist_ok=True)
    if not warp.register(ctx, ctx.paths.exit_wgcf_dir(code)):
        raise WgtError(f"could not register a WARP account for jump '{code}'")
    # The stored copy carries its label as the first line, for whoever opens the file.
    ctx.files.write(ctx.paths.jump_source(code), 0o600,
                    render.with_first_line(raw, f"# exit {code}: ", f"# exit {code}: {label}"))
    e = store.Exit(code, idx, place, provider)
    ops.save_exit(ctx, e)
    if routes is not None:
        set_routes(ctx, e, routes)
    _refresh_exit_lines(ctx, code)
    if ctx.runner.dry_run:
        # Its WARP profile doesn't exist yet in a dry run, so wx-<code>.conf
        # can't be rendered; wg0.conf (its routing) still shows as a diff.
        ctx.out.info(f"[dry-run] would write {ctx.paths.px_conf(code)} and {ctx.paths.wx_conf(code)}")
        ops.write_wg_conf(ctx)
        units.open_firewall(ctx, rules.out_ifs(ctx.cfg, ctx.pub_if, ctx.snap.exits))
        ctx.out.info(f"[dry-run] would start the jump watchdog and check jump '{code}'")
        return
    changed = write_confs(ctx, e)
    _wire_live(ctx, e)
    # A changed config (or a half-up exit) must restart to load it.
    if changed and any_up(ctx, e):
        down(ctx, e)
    _check_new(ctx, e)


def cmd_label(ctx: Ctx, words: List[str]) -> None:
    """jump label <code> <place> [--provider <word>]: what people see of a jump, changed
    without importing it again; its configs' "# exit:" lines follow (wgt-ctl delivers)."""
    usage = 'wgt jump label <code> ["Paris, France"] [--provider Proton|-]'
    if not words:
        raise WgtError(f"usage: {usage}")
    code = words[0]
    e = ctx.snap.exit(code)
    if e is None:
        raise WgtError(f"no jump '{code}'")
    place = store.one_line(" ".join(words[1:])) or ctx.args.exit_label or e.place
    provider = ctx.args.exit_provider or e.provider
    if (place, provider) == (e.place, e.provider):
        ctx.out.info(f"jump '{code}' is already {e.label}")
        return
    new = store.Exit(code, e.idx, place, provider)
    ctx.runner.step(f"Jump '{code}': {e.label} -> {new.label}",   # --label=: a place may start with -
                    f"wgt jump label {code} {shlex.quote('--label=' + e.place)} --provider {e.provider}")
    ops.confirm_then_lock(ctx, f"Rename jump {code}?", default_yes=True)
    convert_db(ctx)
    ops.save_exit(ctx, new)
    src = ctx.paths.jump_source(code)
    text = store.read_text(src)
    if text:
        ctx.files.write(src, 0o600, render.with_first_line(text, f"# exit {code}: ", f"# exit {code}: {new.label}"))
    _refresh_exit_lines(ctx, code)


def convert_db(ctx: Ctx) -> None:
    """An exits.db under an earlier header (one label for place and provider) rewritten in
    today's format, as parse_exits split it, with every jump's configs' "# exit:" lines and
    its stored copy's first line. Setup does it, and so does each command that writes
    exits.db, first: any write puts the file in today's format, and setup would then find
    nothing to convert and leave the other jumps' configs as they were."""
    text = store.read_text(ctx.paths.exit_db)
    if store.exits_current(text):
        return
    ctx.runner.step("Jumps: exits.db in today's format (provider, place): "
                    + "; ".join(f"{e.code} = {e.label}" for e in ctx.snap.exits),
                    f"the copy in {ctx.files.change_dir(ctx.paths.exit_db)} (an older wgt reads only that)")
    ops.rewrite_exits(ctx)
    for e in ctx.snap.exits:
        _refresh_exit_lines(ctx, e.code)
        src = ctx.paths.jump_source(e.code)
        raw = store.read_text(src)
        if raw:
            new = render.with_first_line(raw, f"# exit {e.code}: ", f"# exit {e.code}: {e.label}")
            if new != raw:
                ctx.files.write(src, 0o600, new)


def set_routes(ctx: Ctx, e: store.Exit, routes: Tuple[str, ...]) -> None:
    """Jump <e> carries only <routes> of its configs' traffic (none: all of it): their
    rules on a running wg0 first, new ones in before old ones out, then exits.routes
    (wg0.conf is the caller's). In that order a stop anywhere is finished by a re-run:
    until exits.routes changes, it still says which rules are the old ones."""
    was = ctx.snap.routes.get(e.code, ())
    after = {code: nets for code, nets in ctx.snap.routes.items() if code != e.code}
    if routes:
        after[e.code] = routes
    new_snap = dataclasses.replace(ctx.snap, routes=after)
    if ops.wg_up(ctx):
        for c in ctx.snap.exit_clients(e.code):
            old, new = rules.client_rules(ctx.cfg, ctx.snap, c), rules.client_rules(ctx.cfg, new_snap, c)
            if old != new:
                ctx.runner.sh_lines(rules.rule_cmds(new, up=True))
                ctx.runner.sh_lines(rules.rule_cmds(old, up=False, keep=new))
    if routes != was:
        ops.set_routes(ctx, e.code, routes)


def _refresh_exit_lines(ctx: Ctx, code: str) -> None:
    """The "# exit:" line of <code>'s configs, for its label now (a new --label, or an
    old one made UTF-8): only a comment, so nothing else changes, and wgt-ctl delivers."""
    for c in ctx.snap.exit_clients(code):
        path = ctx.paths.client_conf(ctx.cfg.SERVER_NAME, c.name)
        text = store.read_text(path)
        new = text and render.with_exit_line(ctx.snap, text, c.name)
        if new and new != text:   # not Files.write's "unchanged:" for every other config
            ctx.files.write(path, 0o600, new)


def _read_jump(src: str) -> str:
    """A jump's WireGuard config from a file or "-" (stdin), checked."""
    if src == "-":
        raw = sys.stdin.read()
    else:
        text = store.read_text(src)
        if text is None:
            raise WgtError(f"no such file: {src}")
        raw = text
    render.check_jump_conf(raw)
    return raw


def _wire_live(ctx: Ctx, e: store.Exit) -> None:
    """A new exit's routing: into wg0.conf, live on a running wg0, through
    ufw, and the exit watchdog on."""
    ops.write_wg_conf(ctx)
    if ops.wg_up(ctx):
        ctx.runner.sh_lines(rules.exit_hook_cmds(ctx.cfg, ctx.snap, e, up=True))
        ctx.runner.sh_lines(rules.ipt_cmds(rules.exit_ipt_rules(ctx.cfg, e), up=True))
    units.open_firewall(ctx, rules.out_ifs(ctx.cfg, ctx.pub_if, ctx.snap.exits))
    units.write_watchdog(ctx, EXIT_WATCHDOG)


def _check_new(ctx: Ctx, e: store.Exit) -> None:
    """Bring the new exit up once and see traffic leave through its WARP. Not with wg0
    down: its WARP reaches the jump only by wg0's fwmark rule, and without it a trace
    would pass straight out of this server."""
    ctx.out.log(f"Checking jump '{e.code}'")
    routes = ctx.snap.exit_routes(e.code)
    if not ops.wg_up(ctx):
        ctx.out.warn(f"{ctx.cfg.WG_IF} is down, and its routing through the jump with it: not checked "
                     "(wgt jump test once it's up)")
    else:
        ok, said = probe(ctx, e)
        if ok:
            ctx.out.info(f"jump '{e.code}' works: {said}")
        else:
            ctx.out.warn(f"jump '{e.code}' isn't passing traffic yet ({said}); check: wgt jump test")
    if routes:
        ctx.out.info(f"routes-only: its configs send {routes_text(routes)} through it, and the rest "
                     "out of this server (WARP off)")
    ctx.out.info(f"it goes down when idle and comes up when a device connects; add one: "
                 f"wgt client add <device> --exit {e.code}")


def cmd_routes(ctx: Ctx, words: List[str]) -> None:
    """jump routes <code> [CIDR[,CIDR...]|none]: print a jump's routes, or make it
    routes-only (its configs send only those subnets through it), or a normal jump
    again (none). Live: their rules change on a running wg0, nothing restarts."""
    usage = "wgt jump routes <code> [CIDR[,CIDR...]|none]"
    if not words:
        raise WgtError(f"usage: {usage}")
    ops.no_more_words(words[2:], usage)
    code = words[0]
    if len(words) == 1:
        if ctx.snap.exit(code) is None:
            raise WgtError(f"no jump '{code}' (see: wgt jump list)")
        ctx.out.line(routes_text(ctx.snap.exit_routes(code)))
        return
    routes = parse_routes_arg(ctx, words[1])
    ops.lock_unless_asking(ctx)
    e = ctx.snap.exit(code)
    if e is None:
        raise WgtError(f"no jump '{code}' (see: wgt jump list)")
    if routes:
        refuse_warp_configs(ctx, code)
    undo = f"wgt jump routes {code} {routes_text(ctx.snap.exit_routes(code))}"
    if routes:
        ctx.runner.step(f"Jump '{code}' ({e.label}): its configs send only {routes_text(routes)} through it, "
                        "the rest out of this server", undo)
    else:
        ctx.runner.step(f"Jump '{code}' ({e.label}): its configs send all their traffic through it", undo)
    ops.confirm_then_lock(ctx, f"Change jump {code}'s routes?", default_yes=True)
    convert_db(ctx)
    set_routes(ctx, e, routes)
    ops.write_wg_conf(ctx)
    _refresh_exit_lines(ctx, code)
    if routes:
        ctx.out.info(f"its configs have WARP off (wgt client add <device> --exit {code}); while it's down, "
                     f"{routes_text(routes)} is blocked for them, the internet isn't")


def cmd_remove(ctx: Ctx, words: List[str]) -> None:
    """jump remove <code>: refused while clients use it; removes its tunnels,
    routing, firewall rules, WARP account and jump config (and their copies)."""
    ops.no_more_words(words[1:], "wgt jump remove <code>")
    code = words[0] if words else pick_exit(ctx, "remove")
    if not store.valid_exit_code(code):   # it names a directory that gets deleted below
        raise WgtError(f"no jump '{code}' (see: wgt jump list)")
    ops.lock_unless_asking(ctx)
    e = ctx.snap.exit(code)
    if e is None:
        ops.lock_as_seen(ctx)
        confs, dirs = _jump_files(ctx, code)
        if not any(os.path.exists(path) for path in confs + dirs) and code not in ctx.snap.routes:
            raise WgtError(f"no jump '{code}' (see: wgt jump list)")
        ctx.out.info(f"finishing an earlier remove of jump '{code}'")
        _remove_jump_files(ctx, code)
        return
    users = " ".join(c.name for c in ctx.snap.exit_clients(code))
    if users:
        raise WgtError(f"configs use jump '{code}': {users}; remove them first (wgt client remove <config>)")
    ctx.runner.step(f"Remove jump '{code}' ({e.label}): its tunnels, routing, WARP account and jump config",
                    f"wgt jump add {code} <wg.conf>")
    ops.confirm_then_lock(ctx, f"Remove jump {code}?")
    convert_db(ctx)
    down(ctx, e)
    if ops.wg_up(ctx):
        ctx.runner.sh_lines(rules.ipt_cmds(reversed(rules.exit_ipt_rules(ctx.cfg, e)), up=False))
        ctx.runner.sh_lines(rules.exit_hook_cmds(ctx.cfg, ctx.snap, e, up=False))
    units.close_firewall(ctx, rules.exit_ifs(e))
    ops.remove_exit(ctx, code)
    _remove_jump_files(ctx, code)


def _jump_files(ctx: Ctx, code: str) -> Tuple[List[str], List[str]]:
    """What a jump leaves on disk, and _remove_jump_files deletes (cmd_remove finishes
    a remove while any is left): its configs, then its WARP account's directory, that
    account's change copies (a rotated account's old keys) and a stopped rotate's new one."""
    wgcf_dir = ctx.paths.exit_wgcf_dir(code)
    return ([ctx.paths.px_conf(code), ctx.paths.wx_conf(code), ctx.paths.jump_source(code)],
            [wgcf_dir, ctx.files.copies_dir(wgcf_dir), ctx.paths.wgcf_scratch(wgcf_dir)])


def _remove_jump_files(ctx: Ctx, code: str) -> None:
    """A jump already out of exits.db: wg0.conf without it, its files and keys,
    and the watchdog if it was the last. Safe to repeat: the watchdog goes first, as
    once the files are gone a re-run finds nothing left to finish (its routes go before
    them for the same reason)."""
    ops.write_wg_conf(ctx)
    if code in ctx.snap.routes:
        ops.set_routes(ctx, code, ())
    if not ctx.snap.exits:
        units.remove_timer(ctx, EXIT_WATCHDOG)
        ctx.runner.run(["systemctl", "daemon-reload"])
    confs, (wgcf_dir, copies, scratch) = _jump_files(ctx, code)
    for path in confs:
        ctx.files.forget(path)
    if os.path.isdir(wgcf_dir):
        for name in os.listdir(wgcf_dir):
            ctx.files.forget(os.path.join(wgcf_dir, name))
    ctx.files.remove_tree(wgcf_dir)
    ctx.files.remove_tree(copies)
    ctx.files.remove_tree(scratch)


def cmd_test(ctx: Ctx, words: List[str]) -> int:
    """wgt jump test [<code>]: bring each jump (or that one) up and check it end to end."""
    code = words[0] if words else ""
    ops.no_more_words(words[1:], "wgt jump test [<code>]")
    if code and not ctx.snap.exit(code):
        raise WgtError(f"no jump '{code}' (see: wgt jump list)")
    with ops.locked(ctx):   # the jumps exits.db lists once no one is changing it; probing locks for each
        pass
    ctx.out.log(f"Jump test: {code}" if code else "Jump tests")
    res = results.Results(out=ctx.out.line)
    run_tests(ctx, res, bring_up=True, only=code)
    return results.report(ctx, res)


def path_result(res: results.Results, label: str, warp: bool, tr: str) -> None:
    """One way out: <tr> (a trace summary) must answer, with WARP or without."""
    ok = bool(tr) and live.is_warp_trace(tr) == warp
    res.result("PASS" if ok else "FAIL", f"{label:<22} {'warp' if warp else 'plain':<6} {tr or 'no answer'}")


def cmd_tunnel_test(ctx: Ctx, words: List[str]) -> int:
    """wgt tunnel test: every way out a config can take (each exit, with and
    without WARP), traced through Cloudflare. Idle jumps are brought up for it
    and taken down again."""
    ops.no_more_words(words, "wgt tunnel test")
    with ops.locked(ctx):   # as jump test: the jumps once no one is changing them; probing locks for each
        pass
    ctx.out.log("Tunnel tests")
    res = results.Results(out=ctx.out.line)
    host = ctx.snap.host_label()
    path_result(res, host, False, live.trace_summary(live.trace(ctx.runner)))
    path_result(res, host, True, live.trace_summary(live.trace(ctx.runner, "--interface", ctx.cfg.WARP_IF)))
    for e in ctx.snap.exits:
        label = ctx.snap.jump_label(e.code)
        routes = ctx.snap.exit_routes(e.code)
        if routes:
            res.result("SKIP", f"{label:<22} routes-only ({routes_text(routes)}): not a way out to the internet")
            continue

        def both(e: store.Exit = e, label: str = label) -> None:
            path_result(res, label, False, trace(ctx, e, e.px))
            path_result(res, label, True, trace(ctx, e))
        probed(ctx, res, e, both, f"{label:<22}")
    return results.report(ctx, res)


def cmd_tunnel(ctx: Ctx, words: List[str]) -> Optional[int]:
    """wgt tunnel <command>: only test for now, so no command means test."""
    ops.require_setup(ctx)
    return ops.dispatch(ctx, "tunnel", words or ["test"], {"test": cmd_tunnel_test})


def cmd_exit(ctx: Ctx, words: List[str]) -> Optional[int]:
    """wgt jump (or exit) <command>: dispatch; no command means list."""
    ops.require_setup(ctx)
    return ops.dispatch(ctx, "jump", words, EXIT_COMMANDS)


# --- checks ---

def tables_ok(ctx: Ctx, e: store.Exit) -> bool:
    """Its tables have blackhole fallbacks and the fwmark rule points at the jump."""
    r = ctx.runner
    client_table, jump_table, mark = rules.exit_wtable(e), rules.exit_ptable(e), rules.exit_mark(e)
    if f"fwmark {mark:#x} lookup {jump_table}" not in live.rules(r):
        return False
    # IPv6 too: the jump table's stops WARP-off clients' IPv6.
    return all("\nblackhole default" in "\n" + live.table(r, fam, table)
               for table in (jump_table, client_table) for fam in ctx.cfg.families())


def _warp_off(users: List[store.Client]) -> int:
    """How many of a jump's configs go without WARP (straight through the jump)."""
    return sum(1 for c in users if not store.name_warp(c.name))


def client_rules_ok(ctx: Ctx, e: store.Exit) -> bool:
    """As many rules to its WARP table and its jump table as its configs' rules say
    (rules.client_rules): one per address, to the one or the other (WARP off), or a
    routes-only jump's one per subnet to the jump table."""
    users = ctx.snap.exit_clients(e.code)
    for fam in ctx.cfg.families():
        lines = [line for line in live.rules(ctx.runner, fam).splitlines() if "fwmark" not in line]
        specs = [spec for c in users for f, spec in rules.client_rules(ctx.cfg, ctx.snap, c) if f == fam]
        for table in (rules.exit_wtable(e), rules.exit_ptable(e)):
            want = sum(1 for spec in specs if re.search(rf"lookup {table}\b", spec))
            if sum(1 for line in lines if re.search(rf"lookup {table}\b", line)) != want:
                return False
    return True


def routes_checks(ctx: Ctx, res: results.Results, e: store.Exit) -> None:
    """An up routes-only jump: its tunnel handshaking. Nothing is traced through it: its
    configs' internet never takes it, and the far end may route only its own subnets."""
    res.check(f"jump {e.code}: jump tunnel {e.px} handshake within {WATCHDOG_STALE}s",
              live.hs_recent(ctx.runner, e.px, WATCHDOG_STALE, ctx.clock()))
    res.result("SKIP", f"jump {e.code}: routes-only ({routes_text(ctx.snap.exit_routes(e.code))}): "
                       "internet not traced through it (its configs' leaves from this server)")


def tunnel_checks(ctx: Ctx, res: results.Results, e: store.Exit) -> None:
    """An up exit: both tunnels handshaking, and traffic leaving through its WARP."""
    for kind, ifc in (("jump", e.px), ("WARP", e.wx)):
        res.check(f"jump {e.code}: {kind} tunnel {ifc} handshake within {WATCHDOG_STALE}s",
                  live.hs_recent(ctx.runner, ifc, WATCHDOG_STALE, ctx.clock()))
    plain_check(ctx, res, e)
    tr = trace(ctx, e)
    if live.is_warp_trace(tr):
        res.result("PASS", f"jump {e.code}: WARP traffic exits through WARP ({tr})")
    else:
        res.result("FAIL", f"jump {e.code}: no WARP trace through {e.wx} ({tr or 'no answer'})")


def run_tests(ctx: Ctx, res: results.Results, bring_up: bool = False, only: str = "") -> None:
    """The jump checks (<only>: that jump's alone); with <bring_up> (jump test)
    an idle exit is brought up for its tunnel checks and taken down again."""
    r = ctx.runner
    if not ctx.snap.exits:
        res.result("SKIP", "jumps (none)")
        return
    for e in ctx.snap.exits:
        if only and e.code != only:
            continue
        res.check(f"jump {e.code}: tables with blackhole fallbacks, fwmark rule to the jump", tables_ok(ctx, e))
        users = ctx.snap.exit_clients(e.code)
        off = _warp_off(users)
        routes = ctx.snap.exit_routes(e.code)
        if routes:
            res.check(f"jump {e.code}: rules of its {len(users)} client(s): {routes_text(routes)} via the jump, "
                      "the rest via this server's IP", client_rules_ok(ctx, e))
        else:
            res.check(f"jump {e.code}: one rule per address of its {len(users)} client(s)"
                      + (f" ({off} without WARP, via the jump)" if off else ""), client_rules_ok(ctx, e))
        checks = routes_checks if routes else tunnel_checks
        act = active_count(ctx, e.code)
        if not bring_up and act > 0 and state(ctx, e) == "up, no WARP" and not needs_wx(ctx, e):
            if routes:
                routes_checks(ctx, res, e)
            else:
                res.check(f"jump {e.code}: jump tunnel {e.px} handshake within {WATCHDOG_STALE}s "
                          "(only WARP-off clients active; its WARP idle)",
                          live.hs_recent(r, e.px, WATCHDOG_STALE, ctx.clock()))
                plain_check(ctx, res, e)
        elif bring_up or is_up(ctx, e):
            probed(ctx, res, e, lambda: checks(ctx, res, e))   # noqa: B023 (run at once)
        elif act > 0:
            res.result("FAIL", f"jump {e.code}: not (fully) up while {act} client(s) are active "
                               "(the watchdog brings it up within 10s)")
        elif any_up(ctx, e):   # one tunnel of it up, and nothing keeping it: not idle yet
            res.result("WARN", f"jump {e.code}: {state(ctx, e)} with no active devices "
                               "(the watchdog takes it down within 10s)")
        else:
            res.result("PASS", f"jump {e.code}: idle, no active devices (comes up when one connects; "
                               f"'wgt jump test' checks it live)")
    res.check(watchdog(EXIT_WATCHDOG).check_text, live.timer_on(r, EXIT_WATCHDOG))


EXIT_COMMANDS = {"list": cmd_list, "add": cmd_add, "label": cmd_label, "routes": cmd_routes, "remove": cmd_remove,
                 "test": cmd_test}
