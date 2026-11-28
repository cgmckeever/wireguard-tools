"""`wgt warp rotate`: new WARP accounts, for this server's own WARP and its jumps'.
Apart from warp.py because it starts and probes tunnels, and exits imports warp."""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING, List, Optional

from . import exits, live, ops, results, store, units, warp
from .errors import WgtError

if TYPE_CHECKING:
    from .ctx import Ctx

USAGE = "wgt warp rotate [host|<jump code>|all]"


def new_warp_account(ctx: Ctx, d: str) -> None:
    """Register a new WARP account for <d> (a wgcf directory): registered in a
    scratch directory first, so a refusal changes nothing; then its account and
    profile replace the old ones (which are backed up like any changed file)."""
    tmp = ctx.paths.wgcf_scratch(d)
    if not ctx.runner.dry_run:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        if not warp.register(ctx, tmp, home=d):   # its log outlives tmp
            raise WgtError("WARP refused a new registration; nothing changed (retry later)")
        if ctx.runner.dry_run:
            return
        for path in (ctx.paths.wgcf_account(d), ctx.paths.wgcf_profile(d)):
            fresh = store.read_text(os.path.join(tmp, os.path.basename(path)))
            if not fresh:
                raise WgtError(f"wgcf made no {os.path.basename(path)}; nothing changed")
            ctx.files.write(path, 0o600, fresh)
    finally:
        if not ctx.runner.dry_run:
            shutil.rmtree(tmp, ignore_errors=True)   # a refused registration's leftovers too


def rotate_host_warp(ctx: Ctx, res: results.Results) -> None:
    """The server's own WARP: a new account, warp.conf rewritten, warp restarted
    (warp.* configs pause for a few seconds), then traced."""
    ctx.out.log("New WARP account for this server")
    new_warp_account(ctx, ctx.paths.wgcf_dir)
    if ctx.runner.dry_run:
        ctx.out.info(f"[dry-run] would rewrite {ctx.cfg.warp_conf} and restart {ctx.cfg.WARP_IF}")
        return
    changed = ctx.files.write_config(ctx.cfg.warp_conf, 0o600, warp.render_profile(ctx, ctx.paths.wgcf_profile()))
    # "Rotate WARP now?" agreed to the restart (its step says warp. configs pause): asked
    # again here, a no would leave the new account written and warp running the old one.
    units.start_unit(ctx, ctx.cfg.WARP_IF, changed, agreed=True)
    exits.wait_hs(ctx, ctx.cfg.WARP_IF, 15)   # a fresh account's first handshake
    exits.path_result(res, "host", True, live.trace_summary(live.trace(ctx.runner, "--interface", ctx.cfg.WARP_IF)))


def rotate_jump_warp(ctx: Ctx, res: results.Results, e: store.Exit) -> bool:
    """A jump's WARP: a new account, wx-<code>.conf rewritten; the jump is taken
    down if up (the watchdog brings it back for its configs). True: to be probed."""
    ctx.out.log(f"New WARP account for jump {e.code}")
    new_warp_account(ctx, ctx.paths.exit_wgcf_dir(e.code))
    if ctx.runner.dry_run:
        ctx.out.info(f"[dry-run] would rewrite {ctx.paths.wx_conf(e.code)} and restart the jump if it's up")
        return False
    exits.write_confs(ctx, e)
    if exits.any_up(ctx, e) and not exits.down(ctx, e, check=False):
        res.check(f"jump {e.code}: down for its new WARP account", False)    # the others still rotate
        return False
    return True


def probe_jump_warp(ctx: Ctx, res: results.Results, e: store.Exit) -> None:
    """A rotated jump, brought up and traced through its new WARP."""
    exits.probed(ctx, res, e, lambda: exits.path_result(res, ctx.snap.jump_label(e.code), True, exits.trace(ctx, e)))


def cmd_warp_rotate(ctx: Ctx, words: List[str]) -> int:
    """wgt warp rotate [host|<jump>|all]: new WARP accounts (new keys, a new
    Cloudflare identity) for this server's own WARP (default), a jump's, or
    all of them. Device configs don't change."""
    ops.no_more_words(words[1:], USAGE)
    which = words[0] if words else "host"
    ops.lock_unless_asking(ctx)   # the jumps are the ones exits.db lists once no one else is changing it
    host_too = which in (store.HOST_EXIT, store.ALL_JUMPS)
    if not host_too and not ctx.snap.exit(which):
        raise WgtError(f"no jump '{which}' (host, all, or one of: "
                       f"{', '.join(e.code for e in ctx.snap.exits) or 'no jumps'})")
    jumps = ctx.snap.exits if which == store.ALL_JUMPS else [e for e in ctx.snap.exits if e.code == which]
    # A routes-only jump runs no WARP (its configs can't have it): nothing to rotate.
    routes_only = [e for e in jumps if ctx.snap.exit_routes(e.code)]
    if routes_only and which != store.ALL_JUMPS:
        raise WgtError(f"jump {which} is routes-only: it has no WARP to rotate")
    for e in routes_only:
        ctx.out.info(f"jump {e.code}: routes-only, no WARP: skipped")
    jumps = [e for e in jumps if e not in routes_only]
    names = (["this server"] if host_too else []) + [f"jump {e.code}" for e in jumps]
    # As README says: a jump goes down whole, its plain configs too, not only its warp. ones.
    pauses = (["this server's warp. configs pause for a few seconds"] if host_too else []) \
        + (["a jump's configs, plain ones too, stop until the watchdog brings it back"] if jumps else [])
    ctx.runner.step(f"New WARP accounts for: {', '.join(names)} (the old ones are backed up; "
                    f"{'; '.join(pauses)})", "restore the backed-up wgcf files, then wgt setup")
    ops.confirm_then_lock(ctx, "Rotate WARP now?")
    if not warp.install_wgcf(ctx):
        raise WgtError("wgcf is needed to register WARP")
    res = results.Results(out=ctx.out.line)
    if host_too:
        rotate_host_warp(ctx, res)
    rotated = [e for e in jumps if rotate_jump_warp(ctx, res, e)]
    # The changes are made: the checks (a minute or more each) go without the lock,
    # so the watchdogs keep the other jumps and the static addresses going meanwhile.
    ops.release_lock(ctx)
    for e in rotated:
        probe_jump_warp(ctx, res, e)
    return results.report(ctx, res)


def cmd_warp(ctx: Ctx, words: List[str]) -> Optional[int]:
    """wgt warp <command>: only rotate for now."""
    ops.require_setup(ctx)
    if not words:
        raise WgtError(f"usage: {USAGE}")
    return ops.dispatch(ctx, "warp", words, {"rotate": cmd_warp_rotate})
