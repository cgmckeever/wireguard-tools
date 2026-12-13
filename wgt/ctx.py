"""The command line (Args) and what every command works with (Ctx): the
server's paths, settings, files and a Runner. Commands import Ctx only for
type hints."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Tuple

from . import host, store
from .config import Config, resolve, server_number_word
from .const import SETTING_KEYS, Paths
from .errors import WgtError
from .system import Files, Out, Runner

# Flags that set a setting, and the setting they set.
SETTING_FLAGS = {
    "--name": "SERVER_NAME", "--subnet": "WG_SUBNET", "--subnet6": "WG_SUBNET6", "--port": "WG_PORT",
    "--mtu": "WG_MTU", "--warp-mtu": "WARP_MTU", "--dns": "WG_DNS", "--endpoint": "ENDPOINT",
    "--wg-if": "WG_IF", "--warp-if": "WARP_IF", "--table": "RT_TABLE", "--allowed-ips": "CLIENT_ALLOWED_IPS",
    "--history-months": "HISTORY_MONTHS",
}


def _warp_choice(value: str) -> str:
    choice = value.replace(" ", "")
    if choice not in ("on", "off", "on,off", "off,on", "both"):
        raise WgtError(f"--warp takes on, off or on,off: '{value}'")
    return choice


def _provider(value: str) -> str:
    """--provider's word: whose network a jump is (store.PROVIDER_RULE), "-" for none."""
    if not store.valid_provider(value):
        raise WgtError(f"--provider must be {store.PROVIDER_RULE}, or - for none: '{value}'")
    return value


# Flags that take a value but aren't settings: the Args field, and how to read it.
ARG_FLAGS: Dict[str, Tuple[str, Callable[[str], str]]] = {
    "--exit": ("exit_codes", str), "--label": ("exit_label", store.one_line),
    "--provider": ("exit_provider", _provider), "--warp": ("warp", _warp_choice),
    "--location": ("location", store.one_line), "--device-number": ("device_number", str), "--group": ("groups", str),
    "--routes": ("routes", str), "--server-number": ("server_number", str),
}
VALUE_FLAGS = (*SETTING_FLAGS, *ARG_FLAGS)
BOOL_FLAGS = {
    "--dry-run": "dry_run", "--yes": "yes", "-y": "yes", "--force": "force", "--new-server-keys": "new_server_keys",
    "--purge": "purge", "--old-names": "old_names",
    "--follow": "follow", "-f": "follow", "--no-follow": "no_follow", "--tsv": "tsv",
    "--all": "all", "--step": "step", "--watch": "watch", "--alert": "alert",
}

# Only these commands change the server's settings. Elsewhere a setting would be
# written into wg0.conf (a peer change rewrites it) without being saved or applied,
# and take effect, unasked, at the next restart.
SETTINGS_COMMANDS = ("setup", "restore")
# ... except this one, which a client command uses for the config it makes.
CLIENT_SETTING = "CLIENT_ALLOWED_IPS"


def settings_env(args: Args, cmd: str, environ: Mapping[str, str]) -> Mapping[str, str]:
    """The environment <cmd> may take settings from; a setting flag it can't use is refused."""
    if cmd in SETTINGS_COMMANDS:
        return environ
    allowed = (CLIENT_SETTING,) if cmd == "client" else ()
    for flag, key in SETTING_FLAGS.items():
        if key in args.settings and key not in allowed:
            raise WgtError(f"{flag} is a server setting: wgt setup {flag} <value>")
    return {}


@dataclass
class Args:
    """The command line: the words, plus every flag's value."""

    words: List[str] = field(default_factory=list)
    settings: Dict[str, str] = field(default_factory=dict)
    exit_codes: str = ""
    exit_label: str = ""        # jump add/label --label: where it leaves, for people
    exit_provider: str = ""     # jump add/label --provider: whose network that is
    warp: str = ""              # client add --warp on|off|on,off ("" = both)
    location: str = ""          # setup --location: where this server is, for people
    device_number: str = ""     # client add: the device's static number (wgt-ctl passes the fleet's)
    groups: str = ""            # client add --group: groups for the device
    routes: str = ""            # jump add --routes: the subnets a routes-only jump carries
    server_number: str = ""     # setup --server-number: this server's number (its first setup)
    renumber: bool = False      # set by `wgt number`: setup may change a number it already has
    dry_run: bool = False
    yes: bool = False
    force: bool = False
    new_server_keys: bool = False
    purge: bool = False
    old_names: bool = False     # restore: an archive from before config names said WARP
    follow: bool = False
    no_follow: bool = False
    tsv: bool = False
    all: bool = False           # client disable/enable --all: every config
    step: bool = False          # log/history --step: walk back through it, entry by entry
    watch: bool = False         # client list --watch: the table, redrawn until q
    alert: bool = False         # client list --alert: --watch, and a bell when a config connects
    qr: Optional[bool] = None   # --qr / --no-qr; None: show it when a person is watching
    help: bool = False


def parse(argv: List[str]) -> Args:
    """Split argv into words and flags; flags may come anywhere."""
    a = Args()
    i = 0
    while i < len(argv):
        w = argv[i]
        if w in ("-h", "--help") or (w == "help" and not a.words):
            a.help = True
        elif w in BOOL_FLAGS:
            setattr(a, BOOL_FLAGS[w], True)
        elif w == "--qr":
            a.qr = True
        elif w == "--no-qr":
            a.qr = False
        elif w.startswith("--") and "=" in w and w.split("=", 1)[0] in VALUE_FLAGS:
            _set(a, w.split("=", 1)[0], w.split("=", 1)[1])
        elif w in VALUE_FLAGS:
            if i + 1 >= len(argv):
                raise WgtError(f"{w} needs a value")
            _set(a, w, argv[i + 1])
            i += 1
        elif w.startswith("-") and w != "-":
            raise WgtError(f"unknown option: {w} (see: wgt help)")
        else:
            a.words.append(w)
        i += 1
    return a


def _set(a: Args, flag: str, value: str) -> None:
    """Store a value flag: a setting in a.settings, the others in their own field."""
    if flag in SETTING_FLAGS:
        a.settings[SETTING_FLAGS[flag]] = value
    else:
        field_name, read = ARG_FLAGS[flag]
        setattr(a, field_name, read(value))


@dataclass
class Ctx:
    """Everything a command works with.

    snap is the server's files as last read: the ops helpers that write a
    database (save_client, set_disabled, state_set...) and take_lock reload
    it, so values read from it before such a call are stale after. cfg is
    resolved once at load and not reloaded (setup changes it in place)."""

    args: Args
    paths: Paths
    runner: Runner
    files: Files
    facts: host.Facts
    cfg: Config
    snap: store.Snapshot
    lock_fd: Optional[int] = None
    clock: Callable[[], float] = time.time   # "now" for handshake ages (tests set it)

    @property
    def out(self) -> Out:
        return self.runner.out

    @property
    def pub_if(self) -> str:
        return host.pub_if(self.snap.state, self.facts)

    def reload(self) -> None:
        """Re-read the server's files (after a write; a dry run's would-be
        writes included)."""
        self.snap = store.load(self.paths, self.files.read)


def load(args: Args, paths: Optional[Paths] = None, runner: Optional[Runner] = None,
         env: Optional[Mapping[str, str]] = None, facts: Optional[host.Facts] = None) -> Ctx:
    """Build the Ctx: read the server's files, gather host facts, resolve the
    settings (flag > env > saved > default). Tests pass fakes for the rest."""
    paths = paths or Paths()
    runner = runner or Runner(dry_run=args.dry_run)
    runner.dry_run = runner.dry_run or args.dry_run
    runner.history_file = runner.history_file or paths.history_file
    facts = facts or host.gather(runner)
    snap = store.load(paths)
    saved = store.saved_settings(snap.state, SETTING_KEYS)
    cfg = resolve(args.settings, os.environ if env is None else env, saved,
                  hostname=facts.hostname, routes=facts.routes4, paths=paths)
    cfg.finalize(kernel_ipv6=facts.kernel_ipv6)
    cfg.number_word = server_number_word(snap.state)
    return Ctx(args, paths, runner, Files(paths, runner), facts, cfg, snap)
