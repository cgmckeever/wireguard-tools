"""wgt-ctl's foundations: where things are on a server, the server list
(~/wg-tunnels/fleet/servers/<server>/login, home.py), and reaching a server over ssh."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from .. import store, ui
from ..config import server_number_word
from ..const import REPO_DIR, Paths
from ..ctx import BOOL_FLAGS, VALUE_FLAGS
from ..errors import WgtError
from ..system import Out, atomic_write
from . import home

DEF_DIR = "/opt/wireguard-tools"
DEF_WGT = f"{DEF_DIR}/bin/wgt"
REMOTE = Paths()                                       # where things are on a server
STATE_FILE = REMOTE.state
INBOX = os.path.join(REMOTE.exit_dir, "incoming")

_SSH_BASE = ["-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15"]
# Host keys must already be known (whatever ~/.ssh/config says); only the first
# login to a new machine asks, so you can check the key against your provider's console.
SSH_OPTS = _SSH_BASE + ["-o", "StrictHostKeyChecking=yes"]
SSH_FIRST_LOGIN_OPTS = _SSH_BASE + ["-o", "StrictHostKeyChecking=ask", "-o", "BatchMode=no"]

RESERVED = ("init", "clients", "devices", "summary", "all", "help", "list", "menu")
SERVER_NAME_RULE = f"a letter first, then up to 31 of A-Za-z0-9_- (not {', '.join(RESERVED)} or a command's name)"
# wgt-ctl's own per-server commands.
CTL_COMMANDS = ("pull", "backup", "jump-add", "ssh", "branch", "forget", "remove", "move", "sync", "number")
# The wgt commands (anything else after a server word is a mistake, not a command).
WGT_COMMANDS = ("setup", "summary", "status", "test", "log", "history", "backup", "restore", "rollback", "client",
                "device", "jump", "exit", "tunnel", "warp", "number")

# user@host; never a leading - (ssh would read it as an option).
TARGET = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9.:\[\]-]+$")
CHECKOUT_DIR = re.compile(r"^/[A-Za-z0-9._/-]+$")
BRANCH = re.compile(r"^[A-Za-z0-9._/][A-Za-z0-9._/-]*$")

out = Out()


@dataclass
class Server:
    """A listed server: its folder's name, and the login file's ssh target and checkout."""

    name: str
    target: str
    dir: str = DEF_DIR

    @property
    def wgt(self) -> str:
        return shlex.quote(f"{self.dir}/bin/wgt")


def servers() -> List[Server]:
    """Every folder in fleet/servers/ with a login file, by name. Checked: names become
    local paths, and targets and directories go into ssh and remote commands."""
    found: List[Server] = []
    top = home.servers_dir()
    for name in sorted(os.listdir(top), key=str.lower) if os.path.isdir(top) else []:
        path = home.login_file(name)
        if not os.path.isfile(path):
            continue                       # forgotten (its backups or jump files kept it), or hand-made
        fields = next((line.split() for line in (store.read_text(path) or "").splitlines()
                       if line.split() and not line.lstrip().startswith("#")), [])
        target = fields[0] if fields else ""
        checkout = fields[1] if len(fields) > 1 else DEF_DIR
        if not valid_server(name) or not TARGET.match(target) or not CHECKOUT_DIR.match(checkout):
            raise WgtError(f"{home.shown(path)}: want 'user@host [/checkout/dir]' "
                           f"in a folder named for the server ({SERVER_NAME_RULE})")
        found.append(Server(name, target, checkout))
    return found


def write_login(name: str, target: str, checkout: str = DEF_DIR) -> None:
    """A server's login file: it's listed from then on."""
    where = f" {checkout}" if checkout != DEF_DIR else ""
    write_local(home.login_file(name), f"{target}{where}\n")


NO_SERVERS = "no servers yet (add one: wgt-ctl init)"


def listed() -> List[Server]:
    """servers(), refused if there are none."""
    found = servers()
    if not found:
        raise WgtError(NO_SERVERS)
    return found


def find(sel: str) -> Server:
    """A server by name or list number."""
    for i, s in enumerate(servers(), 1):
        if sel in (s.name, str(i)):
            return s
    raise WgtError(f"no server '{sel}' (wgt-ctl list shows them)")


def pick() -> Server:
    """Ask which server, from the numbered list."""
    listed()
    if not ui.have_tty():
        raise WgtError("no server given (and no terminal to pick one)")
    cmd_list(quick=True)
    reply = ui.ask("  Which server? [number or name] ")
    if not reply:
        raise WgtError("no server chosen")
    return find(reply)


def valid_server(name: str) -> bool:
    """A letter first (so it can't be mistaken for a list number), not a reserved word."""
    return (bool(re.match(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$", name))
            and name not in RESERVED and name not in CTL_COMMANDS and name not in WGT_COMMANDS)


def ssh(target: str, command: str, tty: bool = False, batch: bool = False, capture: bool = False,
        input: Optional[str] = None, errors: str = "replace", notices: bool = False) -> Tuple[int, str]:
    """Run <command> on <target>, under bash whatever root's login shell is
    (a zsh login shell trips over unmatched globs). tty: with a terminal when
    we have one (prompts, QR codes); batch: never prompt, never read stdin (probes).
    Captured output is read as UTF-8 whatever the locale, line endings as sent, and
    starts where <command>'s does: anything a login script prints first is dropped.
    errors: how a byte that isn't UTF-8 is read ("replace": shown as U+FFFD, never
    a traceback; "surrogateescape": kept as it was, for writing back out byte for byte).
    notices: the output is passed through as it comes, its desktop notices (OSC 9:
    an --alert view's) shown on this machine instead (notify.pump)."""
    if capture:
        command = f"printf '%s\\n' {shlex.quote(OUTPUT_MARK)}; {command}"
    command = "bash -c " + shlex.quote(command)
    args = ["ssh"] + SSH_OPTS
    if batch:
        args += ["-n", "-o", "BatchMode=yes"]
    elif tty and sys.stdin.isatty() and sys.stdout.isatty():
        args += ["-t", "-q"]
    args += [target, command]
    if notices and not capture:
        from . import notify
        proc = subprocess.Popen(args, stdout=subprocess.PIPE)
        assert proc.stdout is not None
        notify.pump(proc.stdout.fileno())
        return proc.wait(), ""
    p = subprocess.run(args, input=None if input is None else input.encode("utf-8", errors),
                       stdout=subprocess.PIPE if capture else None,
                       stderr=subprocess.DEVNULL if batch else None,
                       stdin=subprocess.DEVNULL if batch else None)
    if p.returncode == 255 and not batch:
        out.error(f"ssh to {target} failed (unreachable, or its host key isn't known/doesn't match)")
    return p.returncode, own_output((p.stdout or b"").decode("utf-8", errors))


OUTPUT_MARK = "\x1dwgt-ctl output\x1d"   # printed first by a captured command (ssh)


def own_output(text: str) -> str:
    """A captured command's output without what came before its OUTPUT_MARK line (a
    login script's banner, with or without a newline of its own); all of it if the
    command never ran."""
    _, mark, rest = text.partition(OUTPUT_MARK + "\n")
    return rest if mark else text


def can_login(target: str) -> bool:
    return ssh(target, "true", batch=True, capture=True)[0] == 0


def scp(src: str, dest: str) -> bool:
    return subprocess.run(["scp", "-q", "-p"] + SSH_OPTS + [src, dest]).returncode == 0


def q(*args: str) -> str:
    return " ".join(shlex.quote(a) for a in args)


def cmd_list(quick: bool = False) -> None:
    """The numbered server list; quick skips asking each server for its branch and number.
    Otherwise each server's own number is checked against fleet/server-list.json: one a
    server was given on its own is adopted if it's free; anything else is reported."""
    from . import fleet_cmds  # it imports this module
    from .tunnels import staged
    ss = servers()
    if not ss:
        out.info(NO_SERVERS)
        return
    print("")
    seen: Dict[str, str] = {}
    for i, s in enumerate(ss, 1):
        jumps = ",".join(sorted(os.path.basename(f)[:-len(".conf")] for f in staged(s.name)))
        probe, number = "", ""
        if not quick:
            dq = shlex.quote(s.dir)
            # The state file read as is: its number and subnet (a server set up before numbers has
            # only the subnet), even on a server whose checkout predates `wgt number`.
            rc, o = ssh(s.target, f"cd {dq} && b=$(git rev-parse --abbrev-ref HEAD) && c=$(git rev-parse --short HEAD) "
                                  "&& printf '%s@%s\\n' \"$b\" \"$c\" && "
                                  f"{{ sed -n '/^SERVER_NUMBER=/p;/^WG_SUBNET=/p' {q(STATE_FILE)} 2>/dev/null; "
                                  "true; }",
                        batch=True, capture=True)
            probe = o.strip().splitlines()[0] if rc == 0 and o.strip() else "unreachable"
            if rc == 0 and store.state_get(o, "WG_SUBNET"):
                try:
                    seen[s.name] = server_number_word(o)
                except WgtError as e:
                    out.warn(f"{s.name}: {e}")
            number = seen.get(s.name, "")
        note = f"jump files staged: {jumps}" if jumps else ""
        number = f"#{number}" if number.isdigit() else number
        print(f"  {i:>2}) {s.name:<10} {s.target:<24} {number:<6} {probe:<22} {note}".rstrip())
    print("")
    if not quick:
        for line in fleet_cmds.reconcile_numbers(seen):
            (out.info if line.endswith("adopted into the fleet") else out.warn)(line)


def repo_url() -> str:
    """This checkout's origin, as an https URL (servers clone anonymously)."""
    p = subprocess.run(["git", "-C", REPO_DIR, "remote", "get-url", "origin"], stdout=subprocess.PIPE, text=True)
    url = p.stdout.strip()
    if p.returncode != 0 or not url:
        raise WgtError(f"no git remote 'origin' in {REPO_DIR}")
    m = re.match(r"^git@([^:]+):(.+)$", url)   # servers clone anonymously
    return f"https://{m.group(1)}/{m.group(2)}" if m else url


def do_wgt(s: Server, args: List[str]) -> int:
    """Any wgt command, run there. Printed scp hints use this machine's login."""
    return ssh(s.target, f"WGT_SSH_TARGET={shlex.quote(s.target)} {s.wgt} {q(*args)}", tty=True,
               notices="--alert" in args)[0]


def check_branch(branch: str) -> None:
    """A branch name safe to pass to git there (init and move's --branch)."""
    if not BRANCH.match(branch):
        raise WgtError(f"bad branch name: {branch}")


def no_args(cmd: str, args: List[str]) -> None:
    if args:
        raise WgtError(f"wgt-ctl <server> {cmd} takes no arguments (got: {' '.join(args)})")


YES = tuple(flag for flag, field in BOOL_FLAGS.items() if field == "yes")   # --yes, -y: as wgt reads them


def _word_indexes(args: Sequence[str]) -> Iterator[int]:
    """Where wgt's words and flags are in <args>: each value flag's value is skipped."""
    i = 0
    while i < len(args):
        yield i
        i += 2 if args[i] in VALUE_FLAGS else 1


def wgt_words(args: Sequence[str]) -> Iterator[str]:
    """wgt's words and flags as wgt reads them: a value flag's value (--label --dry-run,
    --warp off) is skipped, not read as a word or flag of its own (the flag itself is kept)."""
    return (args[i] for i in _word_indexes(args))


def subcommand(args: Sequence[str]) -> Tuple[str, List[str]]:
    """A command's first word as wgt reads it, flags allowed first (`--yes add phone`:
    add), and <args> without it ("" and <args> if there is none)."""
    i = next((i for i in _word_indexes(args) if not args[i].startswith("-")), None)
    return ("", list(args)) if i is None else (args[i], list(args[:i]) + list(args[i + 1:]))


def flag_given(args: Sequence[str], flag: str) -> bool:
    """<flag> (or <flag>=value) among wgt's flags, not as another flag's value."""
    return any(a == flag or a.startswith(flag + "=") for a in wgt_words(args))


def dry_run(args: Sequence[str]) -> bool:
    """A wgt command run with --dry-run: wgt-ctl takes no number, offers no push and
    delivers nothing for it either (what a sweep reads still refreshes fleet/device-list.json)."""
    return "--dry-run" in wgt_words(args)


def only_yes(cmd: str, args: List[str]) -> bool:
    """For commands whose only option is --yes: refuse anything else; True if given."""
    if set(args) - set(YES):
        raise WgtError(f"usage: wgt-ctl <server> {cmd} [--yes]")
    return any(a in YES for a in args)


def parse_opts(cmd: str, args: List[str], opts: Dict[str, str], help_text: str,
               flags: Sequence[str] = ()) -> Tuple[Dict[str, str], List[str], bool]:
    """A command's options: <opts> (option -> default) with what was given, what follows
    `--` (passed on), and whether any of <flags> came."""
    flagged = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return opts, args[i + 1:], flagged
        if a in flags:
            flagged = True
            i += 1
            continue
        if a not in opts:
            raise WgtError(f"unknown option: {a} ({help_text})")
        if i + 1 >= len(args):
            raise WgtError(f"{cmd}: {a} needs a value")
        opts[a] = args[i + 1]
        i += 2
    return opts, [], flagged


def needs_terminal(cmd: str) -> None:
    """A command about to ask, without --yes: there must be a terminal to ask on."""
    if not ui.have_tty():
        raise WgtError(f"{cmd} needs --yes without a terminal")


def write_local(path: str, text: str, mode: int = 0o600) -> None:
    """A file under ~/wg-tunnels, whole or not at all (its folders made, 0700): the
    server list and numbers aren't recoverable from anywhere else. system.atomic_write:
    synced, and no temp file left behind if it fails."""
    home.make_dir(os.path.dirname(path))
    atomic_write(path, text, mode)


def set_target(s: Server, target: str) -> None:
    """Point a server's login at a new machine (its checkout dir stays)."""
    write_login(s.name, target, s.dir)
