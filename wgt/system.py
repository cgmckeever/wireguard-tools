"""Everything that touches the machine: running commands (dry-run aware),
output, and writing files with backups. Tests swap Runner for FakeRunner,
which records commands instead of running them."""

from __future__ import annotations

import contextlib
import difflib
import fnmatch
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from typing import Callable, Dict, List, Mapping, Optional, Sequence, TextIO, Tuple

from . import store
from .const import KEEP_CHANGES, LOG_TAG, Paths
from .errors import CommandFailed, WgtError

_SECRET = re.compile(r"^(\s*(PrivateKey|PresharedKey)\s*=\s*).*$", re.M)


def atomic_write(path: str, content: str, mode: int) -> None:
    """Write <path> atomically: a private temp file in the same directory
    (created 0600, so a secret is never readable on the way), mode set, synced,
    then renamed over the target."""
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".wg-tools.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(content)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def write_private(path: str, content: str) -> None:
    """A root-only file (mode 600), written atomically. Used where Files.write
    is deliberately skipped: the state file and server keys (no change copies
    of keys; rollback reads the state rather than restoring it)."""
    atomic_write(path, content, 0o600)


# --- marker files in /run (the watchdogs' and jump tests' small notes) ---
# They aren't configuration, so no backups. Written and removed through Files
# (write_marker, remove_markers), which a dry run leaves alone.

def read_marker(path: str) -> int:
    """A marker's number (a timestamp), or 0 if it's missing or not a number."""
    try:
        with open(path) as f:
            value = f.read().strip()
    except OSError:
        return 0
    return int(value) if store.is_uint(value) else 0


def free_bak(path: str, when: float) -> str:
    """<path>.<YYYYmmdd-HHMMSS>.bak (<when>, local time), or .<stamp>.<n>.bak for the
    nth more within that second, so an earlier copy is never overwritten; copy_order
    sorts them by age. (Servers set up earlier may also have .<stamp>.<pid>.bak.)"""
    stem = f"{path}.{time.strftime('%Y%m%d-%H%M%S', time.localtime(when))}"
    # Above every number used this second (a dangling link counts: a copy would be
    # written through it), not the first free one: prune may have removed a lower
    # one, the plain .bak (0) too, and a copy taking its number would sort as the oldest.
    d, head = os.path.split(stem)
    names = os.listdir(d or ".") if os.path.isdir(d or ".") else []
    used = [copy_order(f, os.path.basename(path))[1] for f in names
            if f.startswith(head + ".") and f.endswith(".bak")]
    # The listing compares case; a Mac's file system doesn't: the plain name is checked too.
    if not used and not os.path.lexists(f"{stem}.bak"):
        return f"{stem}.bak"
    n = max(used, default=0) + 1
    while os.path.lexists(f"{stem}.{n}.bak"):
        n += 1
    return f"{stem}.{n}.bak"


def copy_order(name: str, base: str) -> Tuple[str, int]:
    """A change copy's place by age: its timestamp, then its number within that second.
    An older wgt added its pid once more for each copy that second (.<pid>.bak, then
    .<pid>.<pid>.bak): each added one counts one more."""
    stamp, _, rest = name[len(base) + 1: -len(".bak")].partition(".")
    nums = rest.split(".")
    if not all(store.is_uint(n) for n in nums):
        return stamp, 0
    return stamp, int(nums[0]) + len(nums) - 1


def is_copy_of(name: str, base: str) -> bool:
    """True for <base>.<anything>.bak (a change copy); a plain <base>.bak someone made by hand is not one.
    A <base> containing glob characters matches nothing: those would be read
    as a pattern (and no file we manage has them)."""
    return fnmatch.fnmatchcase(name, base + ".*.bak") and not fnmatch.fnmatchcase(base, "*[*?[]*")


def is_secret(path: str, paths: Paths) -> bool:
    """Files whose whole content is a secret (dry-run diffs must not show them)."""
    return path.startswith(paths.psk_dir + "/") or path.endswith((".key", ".psk"))


def redact(text: str) -> str:
    """Strip key values so dry-run diffs and `show` never print secrets."""
    return _SECRET.sub(r"\1<redacted>", text)


class Out:
    """Output in the tools' style: `==> step`, indented info, WARN/ERROR on stderr."""

    def __init__(self, stream: Optional[TextIO] = None, err: Optional[TextIO] = None) -> None:
        self.stream = stream or sys.stdout
        self.err = err or sys.stderr

    @staticmethod
    def _print(text: str, stream: TextIO) -> None:
        """A terminal that's gone must not stop a change half way."""
        with contextlib.suppress(OSError):
            print(text, file=stream, flush=True)

    def log(self, msg: str) -> None:
        self._print(f"==> {msg}", self.stream)

    def info(self, msg: str) -> None:
        self._print(f"    {msg}", self.stream)

    def line(self, text: str = "") -> None:
        """A line as is (tables, blank lines between sections)."""
        self._print(text, self.stream)

    def warn(self, msg: str) -> None:
        self._print(f"WARN: {msg}", self.err)

    def error(self, msg: str) -> None:
        self._print(f"ERROR: {msg}", self.err)


def journal(runner: Runner, tag: str, msg: str) -> None:
    """One line in the journal under <tag> (what `wgt log` shows), and the same line
    in the history file (what `wgt history` shows, kept for HISTORY_MONTHS)."""
    runner.attempt(["logger", "-t", tag, msg])
    runner.record(tag, msg)


def history_context(argv: Sequence[str], env: Mapping[str, str]) -> str:
    """Who made a change: the command, and where it came from (the ssh client's
    address, as wgt-ctl's runs arrive; the sudo user), for the history's lines."""
    cmd = " ".join(["wgt", *argv[1:]]) if argv else "wgt"
    where = []
    if env.get("SSH_CLIENT"):
        where.append("ssh from " + env["SSH_CLIENT"].split()[0])
    if env.get("SUDO_USER"):
        where.append("sudo " + env["SUDO_USER"])
    return "; ".join([cmd, *where])


def history_line(tag: str, msg: str, context: str, when: Optional[float] = None) -> str:
    """One line of the history: UTC time, tag, what happened, [who]."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
    # One line each, the command's own words too (a label with a newline can't forge a line).
    return f"{stamp} {tag}: {' '.join(msg.split())}  [{' '.join(context.split())}]\n"


def history_files(path: str) -> List[str]:
    """The history's files, oldest first: logrotate's path.N[.gz] (N higher is older),
    then the current one."""
    d, name = os.path.split(path)
    try:
        names = os.listdir(d or ".")
    except OSError:
        return []
    old: Dict[int, str] = {}
    for n in names:
        m = re.fullmatch(re.escape(name) + r"\.(\d+)(\.gz)?", n)
        if m:
            # Both .N and .N.gz while logrotate compresses: the plain one (the .gz may be half written).
            k = int(m.group(1))
            if k not in old or not m.group(2):
                old[k] = os.path.join(d, n)
    files = [old[k] for k in sorted(old, reverse=True)]
    return files + ([path] if os.path.isfile(path) else [])


def read_history(path: str) -> List[str]:
    """Every line of the history, oldest first, rotated files included."""
    lines: List[str] = []
    for f in history_files(path):
        opener = gzip.open if f.endswith(".gz") else open
        try:
            with opener(f, "rt", encoding="utf-8", errors="replace") as fh:
                lines += fh.read().splitlines()
        except (OSError, EOFError, zlib.error):   # unreadable, or a .gz cut short: skipped
            continue
    return lines


class Runner:
    """Runs commands. Changes (run/sh/attempt) only print under --dry-run;
    questions (query/ok) always run, so they must change nothing."""

    def __init__(self, dry_run: bool = False, out: Optional[Out] = None):
        self.dry_run = dry_run
        self.out = out or Out()
        self.current_step = "startup"
        self.history_file: Optional[str] = None   # set by ctx.load; None: don't write one

    # --- changes ---

    def run(self, args: Sequence[str], check: bool = True, quiet: bool = False) -> Tuple[int, str]:
        """quiet: the command's output is kept (and its last error line shown if it fails), not
        let through: where our own stdout is a result someone parses (`wgt gateway`)."""
        if self.dry_run:
            self.out.info("[dry-run] " + " ".join(args))
            return 0, ""
        return self._exec(args, check=check, capture=quiet)

    def sh(self, line: str) -> int:
        """A shell line (the rule lines are shell)."""
        return self.run(["bash", "-c", line])[0]

    def run_logged(self, args: Sequence[str], log: str, cwd: str, append: bool = False) -> bool:
        """Run a command in <cwd> with its output going to <log> (umask 077: it
        writes keys there); True if it succeeded. For wgcf, whose output is
        only needed when it fails."""
        if self.dry_run:
            self.out.info(f"[dry-run] (in {cwd}) " + " ".join(args))
            return True
        old = os.umask(0o077)
        try:
            with open(log, "a" if append else "w") as f:
                return subprocess.run(list(args), cwd=cwd, stdout=f, stderr=f).returncode == 0
        except OSError:
            return False
        finally:
            os.umask(old)

    def sh_lines(self, lines: Sequence[str]) -> None:
        for line in lines:
            self.sh(line)

    # --- queries ---

    def query(self, args: Sequence[str], input: Optional[str] = None) -> str:
        """A read-only command's stdout ("" if it fails or can't run)."""
        try:
            return self._exec(args, check=False, input=input, capture=True)[1]
        except OSError:
            return ""

    def attempt(self, args: Sequence[str]) -> bool:
        """Make a change whose failure the caller handles (a timer job must get
        through its whole list). True if it worked; never raises."""
        if self.dry_run:
            self.out.info("[dry-run] " + " ".join(args))
            return True
        return self.ok(args)

    def ok(self, args: Sequence[str]) -> bool:
        """Ask: does this command succeed? Not for changes (see attempt)."""
        try:
            return self._exec(args, check=False, capture=True)[0] == 0
        except OSError:
            return False

    def _exec(self, args: Sequence[str], check: bool, input: Optional[str] = None,
              capture: bool = False) -> Tuple[int, str]:
        try:
            p = subprocess.run(list(args), input=input, text=True, errors="replace",
                               stdout=subprocess.PIPE if capture else None,
                               stderr=subprocess.PIPE if capture else None)
        except OSError as e:
            if not check:
                raise
            raise WgtError(f"cannot run {args[0]}: {e.strerror}") from None
        if check and p.returncode != 0:
            why = (p.stderr or "").strip().splitlines()[-1:] if capture else []
            raise CommandFailed(f"command failed (exit {p.returncode}): {' '.join(args)}"
                                + (f": {why[0]}" if why else ""))
        return p.returncode, p.stdout or ""

    # --- the history ---

    def record(self, tag: str, msg: str) -> None:
        """Append one line to the history file (mode 600: it names addresses). Never
        raises: a full disk or a missing /var/log mustn't stop the change itself."""
        if self.dry_run or not self.history_file:
            return
        line = history_line(tag, msg, history_context(sys.argv, os.environ))
        try:
            fd = os.open(self.history_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode("utf-8", errors="replace"))
            finally:
                os.close(fd)
        except OSError:
            pass

    # --- steps ---

    def step(self, what: str, undo: str = "") -> None:
        """Announce a change and how to undo it; record it in the journal."""
        self.current_step = what
        self.out.log(what)
        if undo:
            self.out.info(f"undo: {undo}")
        if not self.dry_run:
            journal(self, LOG_TAG, f"wgt: {what}")


class FakeRunner(Runner):
    """For tests: records commands instead of running them. `answers` maps a
    command (as a joined string, or a prefix ending in '*') to (returncode, stdout)."""

    def __init__(self, answers: Optional[Dict[str, Tuple[int, str]]] = None, dry_run: bool = False,
                 out: Optional[Out] = None):
        super().__init__(dry_run=dry_run, out=out)
        self.answers = answers or {}
        self.calls: List[str] = []
        self.history: List[str] = []   # what record() would have written

    def record(self, tag: str, msg: str) -> None:
        if not self.dry_run:
            self.history.append(f"{tag}: {msg}")

    def _exec(self, args: Sequence[str], check: bool, input: Optional[str] = None,
              capture: bool = False) -> Tuple[int, str]:
        cmd = " ".join(args)
        self.calls.append(cmd)
        rc, stdout = self.answers.get(cmd, (None, None))
        if rc is None:
            for k, v in self.answers.items():
                if k.endswith("*") and cmd.startswith(k[:-1]):
                    rc, stdout = v
                    break
        if rc is None:
            rc, stdout = 0, ""
        if check and rc != 0:
            raise CommandFailed(f"command failed (exit {rc}): {cmd}")
        return rc, stdout or ""

    def run_logged(self, args: Sequence[str], log: str, cwd: str, append: bool = False) -> bool:
        if self.dry_run:   # as Runner's: it only says so
            return super().run_logged(args, log, cwd, append)
        return self._exec([*args], check=False)[0] == 0

    def changes(self) -> List[str]:
        """The recorded commands, without logger lines."""
        return [c for c in self.calls if not c.startswith("logger ")]


class Files:
    """File writes with backups. Before a file changes, a timestamped copy goes
    to <backup_dir>/files/<its path>; the first copy (or NEW, if we created
    it) is recorded so rollback can restore it. Each file keeps its original
    plus the KEEP_CHANGES newest copies."""

    def __init__(self, paths: Paths, runner: Runner, clock: Callable[[], float] = time.time):
        self.paths = paths
        self.runner = runner
        self.clock = clock
        # A dry run writes nothing, but later steps should see what it would
        # have written (so e.g. wg0.conf's diff after a client change shows):
        # path -> content, or None for a file it would have removed.
        self.pending: Dict[str, Optional[str]] = {}

    def read(self, path: str) -> Optional[str]:
        """A file's text as this run sees it (including a dry run's would-be writes)."""
        if path in self.pending:
            return self.pending[path]
        return store.read_text(path)

    @property
    def out(self) -> Out:
        return self.runner.out

    def change_dir(self, path: str) -> str:
        """Where <path>'s change copies go: files/ plus its own directory."""
        return self.copies_dir(os.path.dirname(os.path.abspath(path)))

    def copies_dir(self, directory: str) -> str:
        """Where change copies of files in <directory> go (files/ + <directory>)."""
        return self.paths.change_dir + os.path.abspath(directory)

    def write(self, path: str, mode: int, content: str) -> bool:
        """Write <content> to <path> if it differs (atomically, after a backup).
        Returns True if it changed; a dry run prints a redacted diff instead."""
        old = self.read(path)
        if old == content:
            self.out.info(f"unchanged: {path}")
            return False
        if self.runner.dry_run:
            if is_secret(path, self.paths):
                self.out.info(f"[dry-run] would write {path} (mode {mode:o}; secret, not shown)")
            else:
                self.out.info(f"[dry-run] would write {path} (mode {mode:o}):")
                diff = difflib.unified_diff(redact(old or "").splitlines(True), redact(content).splitlines(True),
                                            fromfile=path, tofile=f"{path} (new)")
                for line in diff:
                    self.out.info("  " + line.rstrip("\n"))
            self.pending[path] = content
            return True
        self.backup(path)
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
        atomic_write(path, content, mode)
        self.out.info(f"wrote: {path}")
        return True

    def backup(self, path: str) -> None:
        """Copy <path> aside before it changes (a dry run copies nothing)."""
        if self.runner.dry_run:
            return
        orig = "NEW"
        if os.path.exists(path):
            d = self.change_dir(path)
            os.makedirs(self.paths.backup_dir, mode=0o700, exist_ok=True)
            os.chmod(self.paths.backup_dir, 0o700)
            os.makedirs(d, exist_ok=True)
            bak = free_bak(os.path.join(d, os.path.basename(path)), self.clock())
            shutil.copy2(path, bak)
            self.out.info(f"backup: {bak}")
            orig = bak
        os.makedirs(self.paths.wg_dir, mode=0o700, exist_ok=True)
        rec = store.read_text(self.paths.backup_map)
        new = store.backup_record(rec, path, orig)
        if new != (rec or ""):
            write_private(self.paths.backup_map, new)
        self.prune(path)

    def prune(self, path: str) -> None:
        """Keep <path>'s original copy and its KEEP_CHANGES newest change copies."""
        if self.runner.dry_run:
            return
        orig = store.backup_orig(store.read_text(self.paths.backup_map), path)
        copies_dir = self.change_dir(path)
        if not os.path.isdir(copies_dir):
            return
        base = os.path.basename(path)
        copies = sorted((os.path.join(copies_dir, n) for n in os.listdir(copies_dir) if is_copy_of(n, base)),
                        key=lambda p: (copy_order(os.path.basename(p), base), p))   # newest last; ties by name
        kept = 0
        for copy in reversed(copies):
            if copy == orig:
                continue
            kept += 1
            if kept > KEEP_CHANGES:
                os.remove(copy)

    def put(self, path: str, mode: int, content: str) -> bool:
        """Write <content> to <path> if it differs: beside it and renamed (atomic_write),
        with no change copy or backup record, for files that aren't the server's own
        (`wgt gateway`'s link to a puck), which rollback mustn't restore or remove. An
        unchanged file still gets <mode>. True if it changed; a dry run only says so."""
        if self.read(path) == content:
            if not self.runner.dry_run:
                os.chmod(path, mode)
            return False
        if self.runner.dry_run:
            self.out.info(f"[dry-run] would write {path} (mode {mode:o})")
            self.pending[path] = content
            return True
        atomic_write(path, content, mode)
        return True

    def write_config(self, path: str, mode: int, content: str) -> bool:
        """Write a tunnel config; True only if its settings changed. A change in
        comments alone is written but needs no restart (wg-quick reads the file
        only when it starts)."""
        old = self.read(path)
        self.write(path, mode, content)
        return old is None or store.entries(old) != store.entries(content)

    def remove(self, *paths: str) -> None:
        """Delete files (missing ones are fine); a dry run only says so."""
        targets = [p for p in paths if os.path.lexists(p) and not os.path.isdir(p)]
        if not targets:
            return
        if self.runner.dry_run:
            self.out.info("[dry-run] rm -f " + " ".join(targets))
            for p in targets:
                self.pending[p] = None
            return
        for p in targets:
            os.remove(p)

    def write_marker(self, path: str, value: str = "") -> None:
        """A note for a later run, in /run; a dry run leaves none."""
        if self.runner.dry_run:
            return
        with open(path, "w") as f:
            f.write(value)

    def remove_markers(self, *paths: str) -> None:
        """Remove notes (a dry run only says so). Never raises: the watchdogs must
        finish their run, and a stale note only costs that one a wrong guess."""
        for path in paths:
            with contextlib.suppress(OSError):
                self.remove(path)

    def remove_empty_dir(self, path: str) -> None:
        """Remove a directory if it exists and is empty; a dry run only says so."""
        if not os.path.isdir(path) or os.listdir(path):
            return
        if self.runner.dry_run:
            self.out.info(f"[dry-run] rmdir {path}")
            return
        os.rmdir(path)

    def remove_tree(self, path: str) -> None:
        if not os.path.isdir(path):
            return
        if self.runner.dry_run:
            self.out.info(f"[dry-run] rm -rf {path}")
            return
        shutil.rmtree(path)

    def drop_copies(self, path: str) -> None:
        """Delete <path>'s change copies only (a rotate's old keys), keeping the file
        and its backup record."""
        d = self.change_dir(path)
        if os.path.isdir(d):
            base = os.path.basename(path)
            self.remove(*[os.path.join(d, n) for n in os.listdir(d) if is_copy_of(n, base)])

    def forget(self, path: str) -> None:
        """Delete a file these tools created, its change copies and its backup
        record (the copies may hold keys; rollback has nothing to restore)."""
        d = self.change_dir(path)
        targets = [path]
        if os.path.isdir(d):
            base = os.path.basename(path)
            targets += [os.path.join(d, n) for n in os.listdir(d) if is_copy_of(n, base)]
        self.remove(*targets)
        if not self.runner.dry_run:
            rec = store.read_text(self.paths.backup_map)
            if rec is not None:
                write_private(self.paths.backup_map, store.backup_forget(rec, path))

    def restore_original(self, path: str, remove_new: bool) -> None:
        """Restore a file's original copy; files we created are removed if <remove_new>."""
        orig = store.backup_orig(store.read_text(self.paths.backup_map), path)
        if not orig:
            return
        if orig == "NEW":
            if remove_new:
                self.remove(path)
            elif os.path.exists(path):
                self.out.info(f"kept {path} (created by wireguard-tools; --purge deletes it)")
        elif os.path.exists(orig):
            if self.runner.dry_run:
                self.out.info(f"[dry-run] would restore {path} from {orig}")
            else:
                # Beside it, then renamed: a stop mid-copy never leaves a truncated wg0.conf.
                tmp = f"{path}.wgt-restore"
                shutil.copy2(orig, tmp)
                os.replace(tmp, path)
                self.out.info(f"restored {path} from {orig}")
        else:
            self.out.warn(f"original backup {orig} is missing; left {path} as is")
