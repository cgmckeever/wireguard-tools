"""wgt backup and wgt restore: one archive of the server's keys, clients,
jumps and settings, and setting a new server up from it."""

from __future__ import annotations

import glob
import io
import ipaddress
import os
import re
import shlex
import tarfile
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence

from . import clients, config, host, ops, store, units
from .const import (
    HOST_STATE_KEYS,
    KEEP_ARCHIVES,
    LEGACY_SETUP_DONE,
    PRE_NUMBER_COMMIT,
    REPO_DIR,
    SERVER_NUMBER_KEY,
    SET_UP_KEYS,
    SETUP_DONE,
    Paths,
    archive_name,
)
from .ctx import SETTING_FLAGS
from .errors import WgtError
from .system import history_files, write_private

if TYPE_CHECKING:
    from .ctx import Ctx


def _member_path(m: tarfile.TarInfo) -> str:
    """Where an archive member goes: archives hold absolute paths (tar -P), with or without the leading /."""
    return m.name if m.name.startswith("/") else "/" + m.name


def restore_history(ctx: Ctx, archive: str, members: List[str]) -> None:
    """The archive's history (an old server's, in a move): its rotated months are
    written where this server has none, and its current file goes before this
    server's own lines (this restore's among them), so one file runs in order."""
    p = ctx.paths.history_file
    d, name = os.path.split(p)
    rotated = re.compile(re.escape(name) + r"\.\d+(\.gz)?")
    old = [m for m in members if os.path.dirname(m) == d and rotated.fullmatch(os.path.basename(m))]
    with tarfile.open(archive, "r:gz") as t:
        for m in t.getmembers():
            path = _member_path(m)
            if not m.isfile() or (path != p and path not in old):
                continue
            data = t.extractfile(m)
            body = data.read() if data else b""
            if path == p:
                try:
                    with open(p, "rb") as f:
                        here = f.read()
                except OSError:
                    here = b""
                body = join_history(body, here)
            elif os.path.exists(path):
                continue
            write_private(path, body.decode("utf-8", errors="surrogateescape"))   # the same bytes back
    if p in members:
        ctx.out.info(f"history: the archive's kept, ahead of this server's ({p})")


def join_history(archived: bytes, here: bytes) -> bytes:
    """The archive's history ahead of this server's, without the part they share: an
    in-place restore (or a rerun of a stopped one) finds the archive's lines already at
    the start of this server's file, or this server's start already at the archive's end.
    Searched for by here's first line, at line starts only: a few checks, not one per byte."""
    if here.startswith(archived):
        return here
    if not here:
        return archived
    nl = here.find(b"\n")
    first = here[:nl + 1] if nl >= 0 else here
    p = archived.find(first)
    while p != -1:
        # here holds the rest of the archive: from a line start, and ending at a line end
        # (a truncated archive's partial last line isn't joined into here's)
        rest = len(archived) - p
        if (p == 0 or archived[p - 1:p] == b"\n") and len(here) >= rest \
                and archived.startswith(here[:rest], p) and (archived.endswith(b"\n") or rest == len(here)):
            return archived[:p] + here
        p = archived.find(first, p + 1)
    return archived + here


def check_archive(archive: str, paths: Paths) -> List[str]:
    """The archive's members as absolute paths, after checking it is safe to
    extract: it is extracted as root with absolute paths, so anything that
    could land outside the WireGuard directory (.., links, devices) is refused,
    and it must be a wireguard-tools backup (wg-tools.state inside)."""
    try:
        with tarfile.open(archive, "r:gz") as t:
            infos = t.getmembers()
    except (tarfile.TarError, OSError):
        raise WgtError(f"{archive} is not a readable .tar.gz") from None
    members = [_member_path(m) for m in infos]
    for m, name in zip(infos, members):
        if ".." in name.split("/") or m.issym() or m.islnk() or not (m.isfile() or m.isdir()):
            raise WgtError(f"{archive}: refusing an unsafe entry: {m.name}")
    if paths.state not in members:
        raise WgtError(f"{archive} is not a wireguard-tools backup (no {paths.state} inside)")
    return members


def _archive_files(archive: str, wanted: Sequence[str]) -> Dict[str, str]:
    """The text of the archive's files at <wanted> paths, as store.read_text reads one
    (any non-UTF-8 byte kept as it was); one the archive lacks is left out."""
    found = {}
    with tarfile.open(archive, "r:gz") as t:
        for m in t.getmembers():
            path = _member_path(m)
            if path in wanted and m.isfile():
                member = t.extractfile(m)
                found[path] = member.read().decode("utf-8", errors="surrogateescape") if member else ""
    return found


def _archive_state(archive: str, paths: Paths) -> str:
    """The archive's wg-tools.state (restore writes it back)."""
    return _archive_files(archive, [paths.state]).get(paths.state, "")


def old_name_meanings(state: str) -> bool:
    """Set up before names carried WARP (NAMES=3, or the later SETUP_DONE)."""
    return bool(store.state_get(state, LEGACY_SETUP_DONE)) and not store.state_get(state, "NAMES") \
        and not store.state_get(state, SETUP_DONE)


def before_numbers(state: str) -> bool:
    """Made before servers had numbers: every backup since says the server's
    (cmd_backup), whatever it is. Such an archive is restored by the code it was made
    with: this one keeps no 10.9.8.x way of running a server."""
    return not store.state_get(state, SERVER_NUMBER_KEY)


def rebuild_backup_map(ctx: Ctx, keep_map: Optional[str], members: List[str]) -> None:
    """After extracting: keep this server's own backup record (not the
    archive's), and record every restored file as NEW, or its first change
    would keep the restored copy as the file's "original" for rollback."""
    if keep_map is not None:
        write_private(ctx.paths.backup_map, keep_map)
    elif os.path.exists(ctx.paths.backup_map):
        os.remove(ctx.paths.backup_map)
    backup_map = store.read_text(ctx.paths.backup_map) or ""
    for name in members:
        if name.startswith(ctx.paths.wg_dir + "/") and not name.endswith("/") \
                and name != ctx.paths.backup_map and os.path.isfile(name) and not store.backup_orig(backup_map, name):
            backup_map += f"{name}\tNEW\n"
    write_private(ctx.paths.backup_map, backup_map)


def _is_ip(endpoint: str) -> bool:
    """The old server's own address, not a hostname that happens to look like hex."""
    try:
        ipaddress.ip_address(endpoint.strip("[]"))
        return True
    except ValueError:
        return False


def prune_archives(ctx: Ctx, dest_dir: str, short_host: str) -> None:
    """Keep this host's KEEP_ARCHIVES newest: its names sort by date, while
    another host's (<dest_dir> may be shared) would sort anywhere."""
    pattern = os.path.join(glob.escape(dest_dir), archive_name(glob.escape(short_host), "*"))
    archives = sorted(glob.glob(pattern))
    for stale in archives[: max(0, len(archives) - KEEP_ARCHIVES)]:
        os.remove(stale)
        ctx.out.info(f"pruned old archive: {stale}")


def archive_state_number(archive: str, state_path: str, word: str) -> None:
    """Write SERVER_NUMBER=<word> into the archive's copy of the state, leaving the live
    file alone: the archive is read back and written again (whole, or not at all), every
    other member as tar made it. Python's tarfile, so GNU tar and BSD tar alike."""
    tmp = archive + ".tmp"
    try:
        with tarfile.open(archive, "r:gz") as src, tarfile.open(tmp, "w:gz", format=tarfile.GNU_FORMAT) as dst:
            for m in src.getmembers():
                data = src.extractfile(m) if m.isfile() else None
                if data is not None and _member_path(m) == state_path:
                    text = data.read().decode("utf-8", "surrogateescape")
                    raw = store.state_set(text, SERVER_NUMBER_KEY, word).encode("utf-8", "surrogateescape")
                    m.size, data = len(raw), io.BytesIO(raw)
                dst.addfile(m, data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, archive)
    except (tarfile.TarError, OSError) as e:
        for path in (tmp, archive):   # without its number, restore would refuse it as made before numbers
            if os.path.exists(path):
                os.remove(path)
        raise WgtError(f"cannot write the server number into {archive} (removed; back up again): {e}") from None


def cmd_backup(ctx: Ctx, words: List[str]) -> None:
    """Archive keys, configs, clients, jumps and state (mode 600: it holds
    private keys), then prune old archives and change copies."""
    ops.no_more_words(words[1:], "wgt backup [dir]")
    # Absolute: the scp hint below is read from another machine, where a relative one means ~.
    dest_dir = os.path.abspath(words[0]) if words else ctx.paths.backup_dir
    sources = [p for p in (ctx.paths.wg_dir, ctx.paths.sysctl_file, ctx.cfg.dropin_dir) if os.path.exists(p)]
    # The history goes too (its rotated months as well), so a move keeps it.
    history = history_files(ctx.paths.history_file)
    # No restore takes an archive without the state (check_archive). Made after a purge, or a
    # restore stopped before writing it (a move stopped part-way, run again), it would be the
    # newest and stand in for the real one: wgt-ctl backup and move fetch the newest.
    if not sources or not os.path.isfile(ctx.paths.state):
        raise WgtError(f"nothing to back up: no {ctx.paths.state} (not set up here, or purged)")
    ops.take_lock(ctx)   # don't archive mid-change
    # The number goes in the archive, so a restore brings the server back on its own network.
    # A server set up before numbers hasn't saved it yet (its next setup does): only the
    # archive's copy of the state gets it. A backup changes nothing on the server.
    unsaved = "" if store.state_get(ctx.snap.state, SERVER_NUMBER_KEY) else \
        config.server_number_word(ctx.snap.state)
    short_host = host.short_name(ctx.facts.hostname)
    archive = os.path.join(dest_dir, archive_name(short_host, time.strftime("%Y%m%d-%H%M%S")))
    ctx.runner.step(f"Back up {' '.join(sources)} to {archive}", f"rm {archive}")
    if not ctx.runner.dry_run:
        os.makedirs(dest_dir, mode=0o700, exist_ok=True)
        old_umask = os.umask(0o077)
        try:
            # GNU tar exits 1 for "file changed as we read it": the history, appended to by a
            # watchdog meanwhile. The archive is whole; only a higher code is a failure.
            rc, _ = ctx.runner.run(["tar", "-czf", archive, "-P", *sources, *history], check=False)
            if rc > 1:
                raise WgtError(f"tar failed (exit {rc}) writing {archive}")
            if rc == 1:
                ctx.out.info("a file changed while it was archived (the history, as a watchdog wrote): kept as read")
            if unsaved:
                archive_state_number(archive, ctx.paths.state, unsaved)
        finally:
            os.umask(old_umask)
        os.chmod(archive, 0o600)
        prune_archives(ctx, dest_dir, short_host)
        # Archived, so each file's older change copies can go (originals stay).
        for line in (store.read_text(ctx.paths.backup_map) or "").splitlines():
            ctx.files.prune(line.split("\t")[0])
    ctx.out.warn("the archive contains private keys; keep it somewhere safe")
    ctx.out.info("restore on a fresh server: wgt restore <archive>")
    clients.fetch_hint(ctx, archive)


def cmd_restore(ctx: Ctx, words: List[str]) -> None:
    """Set this server up from a backup: keys, clients, WARP accounts, jumps
    and settings come across; the old server's baseline, firewall and
    backup records are dropped and an IP endpoint is re-detected; then setup."""
    if not words:
        raise WgtError("usage: wgt restore <archive.tar.gz>")
    ops.no_more_words(words[1:], "wgt restore <archive.tar.gz>")
    archive = os.path.realpath(words[0])
    if not os.path.isfile(archive):
        raise WgtError(f"no such file: {words[0]}")
    members = check_archive(archive, ctx.paths)
    if ops.is_set_up(ctx):
        raise WgtError("this server is already set up; run 'wgt rollback --purge' first")
    # tar only adds, so a database the archive lacks would survive and mix with it. One
    # just as the archive has it is this restore's own, stopped after extracting: a re-run finishes it.
    p = ctx.paths
    dbs = (p.client_db, p.exit_db, p.exit_routes_db, p.device_db, p.disabled_db, p.disabled_all_db, p.resend_db)
    archived = _archive_files(archive, dbs)
    left = [path for path in dbs if os.path.exists(path) and store.read_text(path) != archived.get(path)]
    if left:
        raise WgtError(f"{' '.join(left)} would mix with the archive; run 'wgt rollback --purge' first")
    if before_numbers(_archive_state(archive, p)):
        raise WgtError(f"{archive} was made before servers had numbers (no {SERVER_NUMBER_KEY} in it), and this "
                       f"version doesn't restore those: restore it with the tools at commit {PRE_NUMBER_COMMIT} "
                       f"(git -C {REPO_DIR} checkout {PRE_NUMBER_COMMIT}, wgt restore, then back to "
                       "this version, pull and wgt setup: the server keeps 10.9.8.0/24 until it's given a number)")
    if old_name_meanings(_archive_state(archive, p)) and not ctx.args.old_names:
        raise WgtError(f"{archive} is from before config names said WARP: its configs named plainly (phone) "
                       "used WARP then, and would leave straight out now. Rename them after restoring, "
                       "and pass --old-names to go ahead")
    ops.lock_unless_asking(ctx)
    has_warp = ctx.paths.wgcf_account() in members
    has_exits = any(re.match(re.escape(ctx.paths.exit_dir) + r"/.*/wgcf-account\.toml$", m) for m in members)
    what = "keys, clients, settings"
    what += " and WARP account" if has_warp else ""
    what += ", jumps" if has_exits else ""
    ctx.runner.step(f"Restore {what} from {archive}", "wgt rollback --purge")
    ops.confirm_then_lock(ctx, "Restore from this backup?")
    keep_map = store.read_text(ctx.paths.backup_map)
    # Everything but the state, which is written below without the old server's host
    # facts, firewall note and detected IP (they don't apply here), nor SETUP_DONE (this
    # server isn't set up until the setup below finishes). Extracted with the rest, a stop
    # before that one write would leave them here, where neither a re-run of restore nor
    # the setup it suggests could get past them (and rollback would act on them). Nor the
    # backup record: this server's own is kept (keep_map), and a re-run must read that one.
    ctx.runner.run(["tar", "-xzpf", archive, "-P", f"--exclude={p.state}", f"--exclude={p.backup_map}",
                    ctx.paths.wg_dir])
    if ctx.runner.dry_run:
        ctx.out.info("[dry-run] would then run: wgt setup")
        return
    state = _archive_state(archive, p)
    endpoint = ["ENDPOINT"] if _is_ip(store.state_get(state, "ENDPOINT")) else []
    for key in (*HOST_STATE_KEYS, *SET_UP_KEYS, *endpoint):
        state = store.state_unset(state, key)
    write_private(p.state, state)
    ctx.reload()
    rebuild_backup_map(ctx, keep_map, members)
    restore_history(ctx, archive, members)
    ctx.out.info("restored; configs: " + " ".join(c.name for c in store.load(ctx.paths).clients))
    if has_warp:
        ctx.out.warn("the WARP account is now on this server too; don't keep running it on the old one")
    if has_exits:
        ctx.out.warn("the jumps' keys and WARP accounts are now here too; remove them from the old server")
    ops.release_lock(ctx)
    ctx.out.log("Setting up")
    flags = setup_flags(ctx)
    # With the flags: a setup stopped before saving them would otherwise go on without them
    # (--new-server-keys, say, the old server's keys kept).
    again = " ".join(["wgt", "setup", *(shlex.quote(f) for f in flags)])
    ctx.out.info(f"if setup stops, fix the cause and run: {again} (the restored files stay in place)")
    cmd = [units.wgt_command(ctx)] + (["--yes"] if ctx.args.yes else []) + ["setup"] + flags
    os.execv(cmd[0], cmd)


def setup_flags(ctx: Ctx) -> List[str]:
    """The setup flags given to restore (--endpoint, --port, --location, --force...),
    passed on to the setup it runs, so a restore can change them."""
    flags = [flag for flag, on in (("--force", ctx.args.force), ("--new-server-keys", ctx.args.new_server_keys)) if on]
    for flag, key in SETTING_FLAGS.items():
        if key in ctx.args.settings:
            flags += [flag, ctx.args.settings[key]]
    if ctx.args.location:
        flags += ["--location", ctx.args.location]
    return flags
