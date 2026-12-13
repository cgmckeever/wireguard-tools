"""What must be true after commands, on a host that changes as they run: the
running state is what booting wg0.conf would give, PostDown leaves nothing, and
no file outlives its config. Then the same with the process killed at every step
of each command, and the command re-run: it has to finish the job.

A new command or hook line gets all of this by being added to the lists here."""

from __future__ import annotations

import contextlib
import copy
import functools
import os
import re
import shlex
import shutil
import signal
from pathlib import Path

import pytest
from conftest import FIXTURES, temp_paths
from fakehost import Died, Host, Kernel

from wgt import backup, checks, cli, devices, exits, host, ops, render, results, rules, server, store, system, ui, units
from wgt.const import ALL_WATCHDOGS, EXIT_WATCHDOG, OLD_NUMBER
from wgt.errors import WgtError
from wgt.host import Facts

FACTS = Facts(kernel_ipv6=True, has_ipv6=True, hostname="boba", routes4="",
              default_route="default via 192.0.2.1 dev eth0")


class World:
    """A fixture server on a fake host, already running."""

    def __init__(self, tmp, monkeypatch, case="exits"):
        self.tmp = str(tmp)
        wg = os.path.join(self.tmp, "wg")
        shutil.copytree(os.path.join(FIXTURES, case, "wg"), wg)
        self.paths = temp_paths(self.tmp)
        os.makedirs(self.paths.run_dir)
        with open(self.paths.server_pub, "w") as f:
            f.write("SERVERPUB=\n")
        with open(self.paths.wgcf_bin, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(self.paths.wgcf_bin, 0o755)
        monkeypatch.setattr(host, "resolve4", lambda name: None)
        monkeypatch.setattr("time.sleep", lambda seconds: None)
        self.kernel = Kernel()
        self.host: Host = None
        # Every config has its files, as on a real server.
        snap = store.load(self.paths)
        name = store.state_get(snap.state, "SERVER_NAME")
        os.makedirs(self.paths.client_dir, exist_ok=True)
        os.makedirs(self.paths.psk_dir, exist_ok=True)
        for c in snap.clients:
            with open(self.paths.client_conf(name, c.name), "w") as f:
                f.write(f"# wireguard-tools client: {c.name} on {name}\n# exit: x\n[Interface]\n")
            with open(self.paths.psk(c.name), "w") as f:
                f.write("PSK=\n")
        self.server_name = name
        self.run(["status"], fn=lambda ctx: ops.write_wg_conf(ctx))
        Host(self.kernel, wg).wg0_up(self.read_conf())
        self.run(["device", "set", "mbp-1", "40"])

    def words(self, argv):
        """A command's words, with a jump config to add if it wants one."""
        if "JUMPFILE" not in argv:
            return argv
        path = os.path.join(self.tmp, "jump.conf")
        shutil.copy(self.paths.jump_source("par-fr"), path)
        return [path if w == "JUMPFILE" else w for w in argv]

    def free_the_jump(self, code):
        for c in store.load(self.paths).exit_clients(code):
            self.run(["client", "remove", c.name])

    def read_conf(self) -> str:
        return store.read_text(self.paths.wg("wg0.conf")) or ""

    def run(self, argv, fn=None, die_at=None, handshakes=None, dry_run=False, monkeypatch=None):
        """One process: its own ctx and runner, on the same kernel and files."""
        self.host = Host(self.kernel, self.paths.wg_dir, die_at=die_at, handshakes=handshakes, dry_run=dry_run)
        ctx = cli.load(cli.parse(list(argv) + ["--yes", "--no-qr"]), paths=self.paths, runner=self.host,
                       env={}, facts=FACTS)
        try:
            return fn(ctx) if fn else cli.command(argv[0])(ctx, ctx.args.words[1:])
        finally:
            ops.release_lock(ctx)

    def problems(self):
        """Everything that should hold on a server at rest."""
        found = []
        fresh = Kernel()
        Host(fresh, self.paths.wg_dir).wg0_up(self.read_conf())
        now, boot = self.kernel.view(), fresh.view()
        for key in now:
            if now[key] != boot[key]:
                found.append(f"running {key} differ from booting wg0.conf")
        down = copy.deepcopy(self.kernel)
        Host(down, self.paths.wg_dir).wg0_down(self.read_conf())
        left = down.rules + sorted(down.routes) + [k for k, v in down.chains.items()
                                                   if [r for r in v if not r.startswith(("-s ", "-d "))]]
        if left:
            found.append(f"PostDown leaves {left[:4]}")

        def at_rest(ctx):
            tests = checks.Tests(ctx)
            found.extend(f"drift: {d}" for d in tests.wg0_drift())
            if store.entries(self.read_conf()) != store.entries(ops.render_wg_conf(ctx)):
                found.append("wg0.conf isn't what this state renders")
            snap = ctx.snap
            names = {c.name for c in snap.clients}
            for c in snap.clients:
                if not os.path.exists(ctx.paths.client_conf(self.server_name, c.name)):
                    found.append(f"{c.name} has no config file")
                if not (store.read_text(ctx.paths.psk(c.name)) or "").strip():
                    found.append(f"{c.name} has no psk")
            for f in os.listdir(ctx.paths.client_dir):
                if f.endswith(".conf") and f[len(self.server_name) + 1:-5] not in names:
                    found.append(f"config file with no entry: {f}")
            for f in os.listdir(ctx.paths.psk_dir):
                if f[:-4] not in names:
                    found.append(f"psk with no entry: {f}")
            found.extend(f"disabled line with no entry: {n}" for n in snap.disabled if n not in names)
            found.extend(f"resend line with no entry: {n}" for n in snap.resend if n not in names)
            found.extend(f"number with no config: {d.name}" for d in snap.devices if not snap.device_clients(d.name))
            found.extend(f"access: {w}" for w in devices.access_wrong(ctx))
            codes = {e.code for e in snap.exits}
            for f in os.listdir(ctx.paths.exit_dir):
                base = f.split(".")[0]
                if base not in codes and base != "incoming":
                    found.append(f"jump file with no jump: {f}")
        self.run(["status"], fn=at_rest)
        return found


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# Each: the command, and what must be true after it (given the World's snapshot).
def has(*names):
    return lambda snap: all(snap.client(n) for n in names)


def hasnt(*names):
    return lambda snap: not any(snap.client(n) for n in names)


def renumbered(n):
    """Server number <n>, and every config to be re-sent (their header changed)."""
    return lambda s: (store.state_get(s.state, "SERVER_NUMBER") == str(n)
                      and sorted(s.resend) == sorted(c.name for c in s.clients))


JOURNEY = [
    (["number", "5"], renumbered(5)),   # the switch first: the rest runs on 10.9.5.0/24
    (["client", "add", "zed", "--exit", "host,par-fr"], has("zed", "warp.zed", "par-fr.zed", "warp.par-fr.zed")),
    (["client", "add", "tab", "--warp", "off", "--group", "home"], has("tab")),
    (["device", "group", "zed", "home,server"], lambda s: "server" in s.device_groups("zed")),
    (["client", "rotate", "zed"], has("zed")),
    (["client", "disable", "warp.zed"], lambda s: s.is_disabled("warp.zed")),
    (["client", "rotate", "warp.zed"], lambda s: s.is_disabled("warp.zed")),
    (["client", "enable", "warp.zed"], lambda s: not s.is_disabled("warp.zed")),
    (["client", "rename", "par-fr.zed", "warp.par-fr.zed9"], has("warp.par-fr.zed9")),
    (["client", "rename", "tab", "warp.tab"], has("warp.tab")),
    (["client", "rename", "warp.tab", "par-fr.tab"], has("par-fr.tab")),
    (["device", "set", "zed", "77"], lambda s: s.device_number("zed") == 77),
    (["device", "rename", "zed", "zed3"],
     lambda s: s.device_number("zed3") == 77 and "home" in s.device_groups("zed3")),
    (["device", "ungroup", "zed3"], lambda s: not s.device_groups("zed3")),
    (["client", "remove", "zed3"], hasnt("zed3")),
    (["client", "remove", "warp.zed3"], hasnt("warp.zed3")),
    (["client", "remove", "warp.par-fr.zed3"], hasnt("warp.par-fr.zed3")),
    (["client", "remove", "par-fr.tab"], hasnt("par-fr.tab")),
    (["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"], lambda s: s.exit("lon-gb")),
    (["client", "add", "lon-gb.tv3"], has("lon-gb.tv3")),
    (["client", "add", "warp.lon-gb.tv3"], has("warp.lon-gb.tv3")),
    (["client", "remove", "lon-gb.tv3"], hasnt("lon-gb.tv3")),
    (["client", "remove", "warp.lon-gb.tv3"], hasnt("warp.lon-gb.tv3")),
    (["jump", "remove", "lon-gb"], lambda s: not s.exit("lon-gb")),
    (["jump", "routes", "nyc-us", "10.20.30.0/24"], lambda s: s.exit_routes("nyc-us") == ("10.20.30.0/24",)),
    (["client", "add", "tv5", "--exit", "nyc-us"],
     lambda s: s.client("nyc-us.tv5") and not s.client("warp.nyc-us.tv5")),
    (["client", "rename", "nyc-us.tv5", "tv5"], has("tv5")),          # they share main's rules
    (["client", "rename", "tv5", "nyc-us.tv5"], has("nyc-us.tv5")),
    (["jump", "routes", "nyc-us", "10.20.30.0/24,192.168.9.0/24"], lambda s: len(s.exit_routes("nyc-us")) == 2),
    (["jump", "routes", "nyc-us", "none"], lambda s: not s.exit_routes("nyc-us")),
    (["client", "remove", "nyc-us.tv5"], hasnt("nyc-us.tv5")),
    (["jump", "add", "lan", "JUMPFILE", "--routes", "10.20.30.0/24"], lambda s: s.exit_routes("lan")),
    (["client", "add", "lan.tv6"], has("lan.tv6")),
    (["client", "remove", "lan.tv6"], hasnt("lan.tv6")),
    (["jump", "remove", "lan"], lambda s: not s.exit("lan") and not s.routes),
    (["client", "remove", "warp.par-fr.tv"], hasnt("warp.par-fr.tv")),   # a disabled one
]


def test_the_host_is_consistent_to_start_with(world):
    assert world.problems() == []


def test_consistent_after_every_command_of_a_long_journey(world):
    for argv, holds in JOURNEY:
        world.run(world.words(argv))
        assert holds(store.load(world.paths)), argv
        assert world.problems() == [], argv


def test_a_second_setup_changes_nothing(world):
    world.run(["setup"])
    before = world.kernel.view(chain_contents=True), world.read_conf()
    calls_at = len(world.host.calls)
    world.run(["setup"])
    assert not any("restart wg-quick@wg0" in c or "stop wg-quick@wg0" in c for c in world.host.calls[calls_at:])
    assert (world.kernel.view(chain_contents=True), world.read_conf()) == before
    assert world.problems() == []


def test_setup_then_purge_with_clients_and_a_jump_leaves_nothing(world):
    """The fixture has jumps and clients: everything setup made goes."""
    world.run(["status"], fn=lambda ctx: (ops.take_lock(ctx), ops.set_routes(ctx, "nyc-us", ("10.20.30.0/24",))))
    world.run(["setup"])
    world.run(["rollback", "--purge"])
    assert world.kernel.rules == [] and world.kernel.routes == set()
    assert "wg0" not in world.kernel.links and world.kernel.peers == {}
    assert not [k for k, v in world.kernel.chains.items() if v], world.kernel.chains
    # What's on disk: nothing of ours but what purge says it leaves.
    left = sorted(os.path.relpath(os.path.join(d, f), world.tmp) for d, _, fs in os.walk(world.tmp) for f in fs)
    assert [f for f in left if f not in ("wgcf", "lock") and not f.startswith("run/")] == [], left


def test_every_hook_line_is_something_wgt_test_or_setup_would_miss(world, monkeypatch):
    """Remove each PostUp route or rule in turn from what's running: drift must notice
    (a line needing an interface that's down is allowed to be absent)."""
    def expectations(ctx):
        return rules.hook_expectations(ctx.cfg, ctx.snap, ctx.pub_if)
    wanted = world.run(["status"], fn=expectations)
    assert len(wanted) > 20
    for family, where, text, needs in wanted:
        if needs and needs not in world.kernel.links:
            continue
        saved = copy.deepcopy(world.kernel)
        if where == "rule":
            shown = [(f, s) for f, s in world.kernel.rules if f == family and rules._rule_as_printed(s) == text]
            assert shown, text
            world.kernel.rules = [x for x in world.kernel.rules if x not in shown]
        else:
            gone = {x for x in world.kernel.routes if x[:2] == (family, where) and x[2].startswith(text)}
            assert gone, (family, where, text)
            world.kernel.routes -= gone
        assert world.run(["status"], fn=lambda ctx: checks.Tests(ctx).wg0_drift()), (family, where, text)
        world.kernel = saved


def test_commands_hold_the_lock_when_they_write(world, monkeypatch):
    """A writer without the lock can lose a watchdog's or another command's change."""
    for name in ("_rewrite", "write_wg_conf"):   # _rewrite: every database write
        real = getattr(ops, name)

        def checked(ctx, *a, _real=real, _name=name, **k):
            assert ctx.lock_fd is not None, f"{_name} without the lock"
            return _real(ctx, *a, **k)
        monkeypatch.setattr(ops, name, checked)
    for argv, _holds in JOURNEY:
        world.run(world.words(argv))


# --- killed at every step, then run again ---

CRASHES = [
    (["client", "add", "zed"], has("zed", "warp.zed"), None),
    (["client", "add", "tab", "--group", "home,server"], has("tab", "warp.tab"), None),
    (["client", "rotate", "warp.par-fr.mbp-1"], has("warp.par-fr.mbp-1"), None),
    (["client", "remove", "warp.par-fr.mbp-1"], hasnt("warp.par-fr.mbp-1"), None),
    (["client", "disable", "warp.par-fr.mbp-1"], lambda s: s.is_disabled("warp.par-fr.mbp-1"), None),
    (["client", "enable", "warp.par-fr.tv"], lambda s: not s.is_disabled("warp.par-fr.tv"), None),
    (["client", "rename", "warp.par-fr.mbp-1", "par-fr.mbp-1b"], has("par-fr.mbp-1b"), None),
    (["client", "rename", "warp.par-fr.tv", "par-fr.tv2"],
     lambda s: s.client("par-fr.tv2") and s.is_disabled("par-fr.tv2"), None),
    (["device", "rename", "mbp-1", "mbp-9"], lambda s: not s.device_clients("mbp-1") and s.device_clients("mbp-9"),
     ["device", "rename", "mbp-1", "mbp-9", "--force"]),
    (["device", "set", "mbp-1", "99"], lambda s: s.device_number("mbp-1") == 99, None),
    (["device", "group", "mbp-1", "server"], lambda s: "server" in s.device_groups("mbp-1"), None),
    (["setup"], lambda s: store.state_get(s.state, "SETUP_DONE") == "1", None),
    (["number", "5"], renumbered(5), None),
    (["setup", "--subnet", "10.3.10.0/24"],   # renumbered, then stopped before the subnet is saved: re-runnable
     lambda s: store.state_get(s.state, "WG_SUBNET") == "10.3.10.0/24"
     and all(c.ip.startswith("10.3.10.") for c in s.clients), None),
    (["setup", "--subnet", "10.2.12.0/22"],   # just past the old one: shifted twice, a config would still be in it
     lambda s: store.state_get(s.state, "WG_SUBNET") == "10.2.12.0/22"
     and all(c.ip.startswith("10.2.12.") for c in s.clients), None),
    (["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"], lambda s: s.exit("lon-gb"), None),
    (["jump", "remove", "nyc-us"], lambda s: not s.exit("nyc-us"), None),
    (["jump", "routes", "nyc-us", "10.20.30.0/24"], lambda s: s.exit_routes("nyc-us") == ("10.20.30.0/24",), None),
    (["jump", "add", "lan", "JUMPFILE", "--routes", "10.20.30.0/24"], lambda s: s.exit_routes("lan"), None),
]


def steps_of(tmp_path, monkeypatch, argv):
    """How many changes a clean run of <argv> makes."""
    w = World(tmp_path / "count", monkeypatch)
    if "nyc-us" in argv:
        w.free_the_jump("nyc-us")
    w.run(w.words(argv))
    return w.host.steps


@pytest.mark.parametrize("argv,holds,again", CRASHES, ids=lambda x: " ".join(x) if isinstance(x, list) else "")
def test_killed_at_any_step_a_rerun_finishes_the_job(tmp_path, monkeypatch, argv, holds, again):
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    total = steps_of(tmp_path, monkeypatch, argv)
    assert total > 0
    for die_at in range(1, total + 1):
        w = World(tmp_path / str(die_at), monkeypatch)
        if "nyc-us" in argv:
            w.free_the_jump("nyc-us")
        with pytest.raises(Died):
            w.run(w.words(argv), die_at=die_at)
        w.run(w.words(again or argv))
        assert holds(store.load(w.paths)), f"{argv} killed at step {die_at}"
        assert w.problems() == [], f"{argv} killed at step {die_at}"


# A device's last config, the device numbered and grouped: its number must move to
# the new device (rename) or go (remove), wherever the first run stopped.
LAST_CONFIG_CRASHES = [
    (["client", "rename", "warp.par-fr.tv", "warp.par-fr.tablet"],
     lambda s: s.device_number("tablet") == 41 and s.device_groups("tablet") == ("home",)
     and s.device_number("tv") is None),
    (["client", "remove", "warp.par-fr.tv"], lambda s: s.device_number("tv") is None),
]


@pytest.mark.parametrize("argv,holds", LAST_CONFIG_CRASHES, ids=lambda x: " ".join(x) if isinstance(x, list) else "")
def test_killed_on_a_devices_last_config_a_rerun_keeps_its_number_right(tmp_path, monkeypatch, argv, holds):
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))

    def numbered(where):
        w = World(where, monkeypatch)
        w.run(["device", "set", "tv", "41"])
        w.run(["device", "group", "tv", "home"])
        return w
    w = numbered(tmp_path / "count")
    w.run(argv)
    total = w.host.steps
    assert total > 0
    for die_at in range(1, total + 1):
        w = numbered(tmp_path / str(die_at))
        with pytest.raises(Died):
            w.run(argv, die_at=die_at)
        w.run(argv)
        assert holds(store.load(w.paths)), f"{argv} killed at step {die_at}"
        assert w.problems() == [], f"{argv} killed at step {die_at}"


@pytest.mark.parametrize("name", ["mbp-1", "nyc-us.phone", "warp.par-fr.tv"])
def test_a_remove_killed_then_a_wg0_restart_leaves_none_of_its_rules(tmp_path, monkeypatch, name):
    """Killed before wg0.conf was rewritten, the config's peer and rules are still in it:
    a wg0 restart (a reboot) puts them back live, and the re-run takes the rules out too,
    or a config given that address next would leave by them."""
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    argv = ["client", "remove", name]
    total = steps_of(tmp_path, monkeypatch, argv)
    for die_at in range(1, total + 1):
        w = World(tmp_path / str(die_at), monkeypatch)
        with pytest.raises(Died):
            w.run(argv, die_at=die_at)
        restart = Host(w.kernel, w.paths.wg_dir)
        restart.wg0_down(w.read_conf())
        restart.wg0_up(w.read_conf())
        w.run(argv)
        assert store.load(w.paths).client(name) is None
        assert w.problems() == [], f"{argv} killed at step {die_at}"


_current: list = []


def _ticking(real):
    """Writes count as steps too: a process can die between any two."""
    @functools.wraps(real)
    def write(path, content, mode):
        if _current and _current[-1].host is not None:
            _current[-1].host.tick()
        return real(path, content, mode)
    return write


@pytest.fixture(autouse=True)
def _track_world(monkeypatch):
    """So file writes can find the Host that's running."""
    real_init = World.__init__

    def init(self, *a, **k):
        _current.append(self)
        real_init(self, *a, **k)
    monkeypatch.setattr(World, "__init__", init)
    yield
    _current.clear()


# --- dry run ---

def file_contents(top):
    """Every file under <top> (the lock aside), path -> bytes."""
    found = {}
    for d, _, files in os.walk(top):
        for f in files:
            path = os.path.join(d, f)
            if os.path.basename(path) != "lock":
                with open(path, "rb") as fh:
                    found[path] = fh.read()
    return found


@pytest.mark.parametrize("argv", [["setup"], ["number", "5"], ["rollback"], ["rollback", "--purge"],
                                  ["client", "add", "zed"],
                                  ["client", "remove", "warp.par-fr.mbp-1"], ["client", "rotate", "warp.par-fr.mbp-1"],
                                  ["client", "rename", "warp.par-fr.mbp-1", "phone2"],
                                  ["client", "disable", "warp.par-fr.mbp-1"],
                                  ["device", "set", "mbp-1", "99"], ["device", "group", "mbp-1", "server"],
                                  ["device", "rename", "mbp-1", "mbp-9"], ["jump", "routes", "nyc-us", "10.20.30.0/24"],
                                  ["watchdog", "exits"], ["watchdog", "warp"],
                                  ["watchdog", "devices"]], ids=" ".join)
def test_a_dry_run_changes_nothing(world, argv):
    """Files (the run dir included), and the running state."""
    before, running = file_contents(world.tmp), world.kernel.view(chain_contents=True)
    world.run([*argv, "--dry-run"])
    assert file_contents(world.tmp) == before
    assert world.kernel.view(chain_contents=True) == running


def test_a_dry_run_leaves_the_watchdogs_markers(world):
    """Their notes for the next run: a dry run must neither write nor clear one."""
    for path in (world.paths.warp_marker, world.paths.exit_marker("par-fr"), world.paths.exit_port_marker("par-fr")):
        with open(path, "w") as f:
            f.write("1\n")
    before = file_contents(world.paths.run_dir)
    for which in ("warp", "exits", "devices"):
        world.run(["watchdog", which, "--dry-run"])
    assert file_contents(world.paths.run_dir) == before


def test_the_longer_questions_dont_wait_with_the_lock_held(world, monkeypatch):
    """The watchdogs skip every run while it's held: a question left waiting would keep
    devices switching to an idle jump blocked. Setup's review (asked even with --yes) and
    client add's exit menu come before it."""
    import fcntl
    asked = []

    def locked():
        fd = os.open(world.paths.lock_file, os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def yes(question, default):
        asked.append((question, locked()))
        return True

    def ask(prompt, gone=""):
        asked.append((prompt, locked()))
        return ""
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "yes", yes)
    monkeypatch.setattr(ui, "ask", ask)
    monkeypatch.setattr(ui, "say", lambda text: None)
    world.run(["setup"])
    assert [q for q, _ in asked] == ["Continue?"]
    ctx = cli.load(cli.parse(["client", "add", "zed", "--no-qr"]), paths=world.paths,
                   runner=Host(world.kernel, world.paths.wg_dir), env={}, facts=FACTS)   # no --yes: the menu
    try:
        cli.command("client")(ctx, ["add", "zed"])
    finally:
        ops.release_lock(ctx)
    assert any(q.lstrip().startswith("Exit") for q, _ in asked) and store.load(world.paths).client("zed")
    assert [q for q, held in asked if held] == []


# --- restarting ---

def test_setup_restarting_wg0_asks_once_before_it_stops(world, monkeypatch):
    """Whoever answers may be connected through wg0: nothing can be asked once it's down."""
    conf = world.paths.wg("wg0.conf")
    with open(conf) as f:
        text = f.read()
    with open(conf, "w") as f:
        f.write(text.replace("ListenPort", "# changed\nMTU = 1\nListenPort"))
    Host(world.kernel, world.paths.wg_dir).wg0_down(world.read_conf())
    Host(world.kernel, world.paths.wg_dir).wg0_up(world.read_conf())
    asked = []

    def confirm(ctx, question, default_yes=False):
        asked.append((question, "wg0" in world.kernel.links))
    monkeypatch.setattr(ops, "confirm", confirm)
    world.run(["setup"])
    assert "wg0" in world.kernel.links
    assert all(up for q, up in asked if "wg0" in q), asked


def test_no_to_bringing_up_wg0_removes_nothing_and_says_nothing_of_it(world, monkeypatch):
    """No PostUp ran: there are no partly applied rules to remove, nor an error to print."""
    from wgt import server
    from wgt.errors import Declined
    Host(world.kernel, world.paths.wg_dir).wg0_down(world.read_conf())
    real = ops.confirm

    def confirm(ctx, question, default_yes=False):
        if question.startswith("Bring up wg0"):
            raise Declined("aborted at: Bring up wg0")
        return real(ctx, question, default_yes)
    downs = []
    monkeypatch.setattr(ops, "confirm", confirm)
    monkeypatch.setattr(server, "run_down_hooks", lambda ctx: downs.append(1))
    with pytest.raises(Declined):
        world.run(["setup"])
    assert downs == [] and "wg0" not in world.kernel.links


def _needing_a_restart(world):
    conf = world.paths.wg("wg0.conf")
    with open(conf) as f:
        text = f.read()
    with open(conf, "w") as f:
        f.write(text.replace("ListenPort", "MTU = 1\nListenPort"))


def test_a_lost_terminal_cant_stop_setup_while_wg0_stops(world, monkeypatch):
    """The stop takes a second on a real server. Found live: a hangup in that second
    killed setup before anything could bring wg0 back."""
    _needing_a_restart(world)
    during, real = [], Host._exec

    def watching(self, args, check, input=None, capture=False):
        if list(args[:2]) == ["systemctl", "stop"] and "wg-quick@wg0" in args:
            during.append(signal.getsignal(signal.SIGHUP))
        return real(self, args, check, input, capture)
    monkeypatch.setattr(Host, "_exec", watching)
    before = signal.getsignal(signal.SIGHUP)
    world.run(["setup"])
    assert during == [signal.SIG_IGN]
    assert signal.getsignal(signal.SIGHUP) == before


def test_setup_brings_wg0_back_if_stopping_it_fails_half_way(world, monkeypatch):
    _needing_a_restart(world)
    real = Host._exec

    def half_stop(self, args, check, input=None, capture=False):
        if list(args[:2]) == ["systemctl", "stop"] and "wg-quick@wg0" in args:
            real(self, args, check, input, capture)
            raise WgtError("systemctl stop failed")
        return real(self, args, check, input, capture)
    monkeypatch.setattr(Host, "_exec", half_stop)
    with pytest.raises(WgtError):
        world.run(["setup"])
    assert "wg0" in world.kernel.links


def test_setup_brings_wg0_back_if_the_firewall_step_fails(world, monkeypatch):
    from wgt import units
    conf = world.paths.wg("wg0.conf")
    with open(conf) as f:
        text = f.read()
    with open(conf, "w") as f:
        f.write(text.replace("ListenPort", "MTU = 1\nListenPort"))

    def broken(ctx, outs, **kw):
        raise OSError("ufw broke")
    monkeypatch.setattr(units, "open_firewall", broken)
    with pytest.raises(OSError):
        world.run(["setup"])
    assert "wg0" in world.kernel.links


def test_no_device_can_handshake_before_the_rules_exist(world):
    """The private key is the last PostUp line: until it's set, no peer can connect."""
    ups = [line for line in world.read_conf().splitlines() if line.startswith("PostUp = ")]
    assert "private-key" in ups[-1] and not any("private-key" in line for line in ups[:-1])


def test_device_rule_stays_in_the_chain_skeleton_contract(world):
    """The watchdog deletes `-s` rules it doesn't want, so the chains' own rules can't start that way."""
    def rows(ctx):
        return rules.device_ipt_rules(ctx.cfg)
    for _cmd, _table, chain, rule in world.run(["status"], fn=rows):
        if chain.startswith("WGT"):
            assert not rule.startswith("-s "), rule



# --- what the reviews found, staying found ---

def test_rotate_killed_after_saving_doesnt_leave_the_old_key_connected(tmp_path, monkeypatch):
    """The reason to rotate is that the old key may be out there."""
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    w = World(tmp_path / "a", monkeypatch)
    old = store.load(w.paths).client("warp.par-fr.mbp-1").pub
    for die_at in range(1, 30):
        w = World(tmp_path / str(die_at), monkeypatch)
        with contextlib.suppress(Died):
            w.run(["client", "rotate", "warp.par-fr.mbp-1"], die_at=die_at)
        w.run(["client", "rotate", "warp.par-fr.mbp-1"])
        assert old not in w.kernel.peers, f"killed at step {die_at}"


def test_a_stopped_warp_rotates_new_account_goes_with_purge_and_jump_remove(world):
    """Its new account is registered in a scratch folder first, removed in a finally that a
    kill or a lost terminal skips (Died here doesn't: it's an exception). What's left holds a
    registered account's key: the jump's remove and rollback --purge delete it too."""
    world.run(["setup"])
    for d in (world.paths.wgcf_dir, world.paths.exit_wgcf_dir("par-fr")):
        scratch = world.paths.wgcf_scratch(d)
        os.makedirs(scratch)
        with open(os.path.join(scratch, "wgcf-account.toml"), "w") as f:
            f.write("account\n")
    world.free_the_jump("par-fr")
    world.run(["jump", "remove", "par-fr"])
    assert not os.path.exists(world.paths.wgcf_scratch(world.paths.exit_wgcf_dir("par-fr")))
    world.run(["rollback", "--purge"])
    left = sorted(os.path.relpath(os.path.join(d, f), world.tmp) for d, _, fs in os.walk(world.tmp) for f in fs)
    assert [f for f in left if f not in ("wgcf", "lock") and not f.startswith("run/")] == [], left


def test_new_server_keys_stopped_anywhere_a_plain_setup_runs_them(tmp_path, monkeypatch):
    """The flag is for one run: re-run without it (it would make yet another pair), setup
    must still bring wg0 onto the key in server.key, with server.pub its own. Otherwise
    every config issued meanwhile carries a key wg0 doesn't run, until some restart."""
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))

    def set_up(where):
        w = World(where, monkeypatch)
        w.run(["setup"])
        return w
    w = set_up(tmp_path / "count")
    w.run(["setup", "--new-server-keys"])
    total = w.host.steps   # this run's own Host
    assert total > 0

    def pub_of(path):
        return (store.read_text(path) or "").strip().replace("PRIV", "PUB")
    for die_at in range(1, total + 1):
        w = set_up(tmp_path / str(die_at))
        with pytest.raises(Died):
            w.run(["setup", "--new-server-keys"], die_at=die_at)
        w.run(["setup"])
        running = w.kernel.key.replace("PRIV", "PUB")
        assert running == pub_of(w.paths.server_key) == store.read_text(w.paths.server_pub).strip(), \
            f"killed at step {die_at}"
        assert w.problems() == [], f"killed at step {die_at}"


def test_setup_refuses_a_new_interface_name_while_the_old_one_runs(world):
    with pytest.raises(WgtError, match="--wg-if"):
        world.run(["setup", "--wg-if", "wg1"])
    assert "wg0" in world.kernel.links


def test_a_failed_setup_leaves_the_databases_on_the_running_subnet(world, monkeypatch):
    from wgt import server
    before = store.read_text(world.paths.client_db)

    def no_warp(ctx):
        raise WgtError("checksum")
    monkeypatch.setattr(server, "provision_warp", no_warp)
    with pytest.raises(WgtError):
        world.run(["setup", "--subnet", "10.77.0.0/24"])
    assert store.read_text(world.paths.client_db) == before
    assert store.state_get(store.load(world.paths).state, "WG_SUBNET") != "10.77.0.0/24"


# --- the life of a server ---

def test_setup_installs_everything_it_says(world):
    world.run(["setup"])

    def units_written(ctx):
        for path, content in units.unit_files(ctx):
            assert store.read_text(path) == content, path
        for e in ctx.snap.exits:
            assert os.path.exists(ctx.paths.px_conf(e.code)) and os.path.exists(ctx.paths.wx_conf(e.code))
    world.run(["status"], fn=units_written)


def test_rollback_cleans_up_even_if_wg0_died_without_its_postdown(world):
    world.run(["setup"])
    world.kernel.links.discard("wg0")     # gone, with its rules still in place
    world.run(["rollback"])
    assert world.kernel.rules == [] and world.kernel.routes == set()
    assert not [k for k, v in world.kernel.chains.items() if v]
    calls = world.host.calls
    assert not ops_is_set_up(world)
    for name in ALL_WATCHDOGS:
        assert any(c.startswith("systemctl disable --now") and f"{name}.timer" in c for c in calls), name
    for e in ("par-fr", "nyc-us"):
        assert any(f"wg-quick@px-{e}" in c and "stop" in c or f"px-{e}" in c and "down" in c for c in calls), e


def ops_is_set_up(world):
    return world.run(["status"], fn=ops.is_set_up)


def test_rollback_restores_forwarding(world):
    world.run(["setup"])
    with open(world.paths.state, "a") as f:
        f.write("ORIG_IP_FORWARD=0\n")
    world.run(["rollback"])
    assert "sysctl -q -w net.ipv4.ip_forward=0" in world.host.calls


def test_ufw_follows_jumps_and_rollback(world, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    assert "51820/udp" in world.kernel.ufw and "route wg0 warp" in world.kernel.ufw
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"]))
    assert any("px-lon-gb" in rule for rule in world.kernel.ufw)
    world.run(["jump", "remove", "lon-gb"])
    assert not any("lon-gb" in rule for rule in world.kernel.ufw)
    world.run(["rollback"])
    assert world.kernel.ufw == set()
    assert not store.state_get(store.load(world.paths).state, "UFW")


def test_a_jumps_new_label_reaches_its_configs_and_an_old_bad_byte_goes(world):
    """Its configs' "# exit:" line names the label: jump add rewrites it (wgt-ctl then
    delivers), which also clears a byte that isn't UTF-8 from an older label."""
    world.run(["setup"])
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"]))
    world.run(["client", "add", "tab", "--exit", "lon-gb"])
    conf = os.path.join(world.paths.client_dir, "boba.lon-gb.tab.conf")
    assert "# exit: lon-gb = London (Proton) (jump" in store.read_text(conf)   # the file is Proton's
    with open(world.paths.exit_db, encoding="utf-8", errors="surrogateescape") as f:
        db = f.read()
    with open(world.paths.exit_db, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(db.replace("London", "L\udce9ndon"))   # as an older wgt saved a Latin-1 label
    text = store.read_text(conf)
    with open(conf, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(text.replace("London", "L\udce9ndon"))
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE"]))
    assert "# exit: lon-gb = L?ndon (Proton) (jump" in store.read_text(conf) and store.is_utf8(store.read_text(conf))
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London, UK"]))
    assert "# exit: lon-gb = London, UK (Proton) (jump" in store.read_text(conf)
    assert world.problems() == []


def test_jump_label_renames_a_jump_and_its_configs_follow(world):
    """wgt jump label: the place and provider changed without importing the jump again;
    exits.db, the stored copy's first line and each config's "# exit:" line follow."""
    world.run(["setup"])
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"]))
    world.run(["client", "add", "tab", "--exit", "lon-gb"])
    conf = os.path.join(world.paths.client_dir, "boba.lon-gb.tab.conf")
    world.run(["jump", "label", "lon-gb", "London, UK", "--provider", "Mullvad"])
    assert "# exit: lon-gb = London, UK (Mullvad) (jump" in store.read_text(conf)
    assert re.search(r"(?m)^lon-gb [0-9]+ Mullvad London, UK$", store.read_text(world.paths.exit_db))
    assert store.read_text(world.paths.jump_source("lon-gb")).startswith("# exit lon-gb: London, UK (Mullvad)\n")
    world.run(["jump", "label", "lon-gb", "--provider", "-"])     # the place kept, no provider
    assert "# exit: lon-gb = London, UK (jump" in store.read_text(conf)
    assert world.problems() == []


def test_setup_puts_an_earlier_exits_db_in_todays_format_and_its_configs_follow(world):
    """A server's exits.db from before providers ("code idx label"): setup rewrites it
    split into provider and place, and each jump config's "# exit:" line with it."""
    world.run(["setup"])
    world.run(world.words(["jump", "add", "chi-us", "JUMPFILE", "--label", "Chicago, IL", "--provider", "-"]))
    world.run(["client", "add", "tab", "--exit", "chi-us"])
    conf = os.path.join(world.paths.client_dir, "boba.chi-us.tab.conf")
    now = store.read_text(world.paths.exit_db) or ""
    old = re.sub(r"(?m)^(\S+ [0-9]+) - ", r"\1 ", now.replace(store.EXITS_HEADER, "# wireguard-tools jumps: code idx "
                                                         "label (wgt jump add)"))
    with open(world.paths.exit_db, "w") as f:
        f.write(old.replace(" Chicago, IL", " Proton Chicago, IL"))   # as a server before providers has it
    text = store.read_text(conf)
    with open(conf, "w") as f:
        f.write(text.replace("# exit: chi-us = Chicago, IL (jump", "# exit: chi-us = Proton Chicago, IL (jump"))
    world.run(["setup"])
    assert store.read_text(world.paths.exit_db) == now.replace(" - Chicago, IL", " Proton Chicago, IL")
    assert "# exit: chi-us = Chicago, IL (Proton) (jump" in store.read_text(conf)
    assert world.problems() == []


def test_a_jump_change_before_setup_converts_every_jump_and_its_configs(world):
    """Pulled, not set up yet: the first command that writes exits.db converts it whole, with
    every jump's configs and stored copy, and says so in the history; setup then has nothing
    left to do. (Any write puts the file in today's format: setup would find it done.)"""
    world.run(["setup"])
    world.run(world.words(["jump", "add", "chi-us", "JUMPFILE", "--label", "Chicago, IL", "--provider", "-"]))
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London", "--provider", "-"]))
    world.run(["client", "add", "tab", "--exit", "chi-us"])
    conf = os.path.join(world.paths.client_dir, "boba.chi-us.tab.conf")
    now = store.read_text(world.paths.exit_db) or ""
    old = re.sub(r"(?m)^(\S+ [0-9]+) - ", r"\1 ", now.replace(store.EXITS_HEADER, "# wireguard-tools jumps: code idx "
                                                         "label (wgt jump add)"))
    with open(world.paths.exit_db, "w") as f:
        f.write(old.replace(" Chicago, IL", " Proton Chicago, IL"))
    text = store.read_text(conf)
    with open(conf, "w") as f:
        f.write(text.replace("# exit: chi-us = Chicago, IL (jump", "# exit: chi-us = Proton Chicago, IL (jump"))
    world.run(["jump", "label", "lon-gb", "London, UK"])              # another jump's change
    assert "# exit: chi-us = Chicago, IL (Proton) (jump" in store.read_text(conf)
    assert store.read_text(world.paths.jump_source("chi-us")).startswith("# exit chi-us: Chicago, IL (Proton)\n")
    assert any(c.startswith("logger ") and "today's format" in c for c in world.host.calls)   # its history line
    assert world.problems() == []


def test_jump_labels_undo_line_puts_the_label_back_even_a_place_starting_with_a_dash(world, monkeypatch):
    from wgt import system
    undos = []
    step = system.Runner.step
    monkeypatch.setattr(system.Runner, "step", lambda self, what, undo="": undos.append(undo) or step(self, what, undo))
    world.run(["setup"])
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label=-London-", "--provider", "-"]))
    undos.clear()
    world.run(["jump", "label", "lon-gb", "London", "--provider", "Mullvad"])
    world.run(shlex.split(undos[0])[1:])
    e = store.load(world.paths).exit("lon-gb")
    assert (e.place, e.provider) == ("-London-", "-")


def test_a_port_ufw_didnt_close_at_rollback_stays_recorded(world, monkeypatch):
    """As in setup: only a port ufw closed leaves UFW_PORTS, so the next rollback retries it."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    real = Host._ufw
    monkeypatch.setattr(Host, "_ufw", lambda self, a: (1, "") if a[1:3] == ["delete", "allow"] else real(self, a))
    world.run(["rollback"])
    state = store.load(world.paths).state
    assert store.state_get(state, "UFW") == "1" and store.state_get(state, "UFW_PORTS") == "51820"
    assert "51820/udp" in world.kernel.ufw
    monkeypatch.setattr(Host, "_ufw", real)
    world.run(["rollback"])
    assert "51820/udp" not in world.kernel.ufw
    assert not store.state_get(store.load(world.paths).state, "UFW_PORTS")


def test_a_new_port_closes_the_old_one_in_ufw(world, monkeypatch):
    """Rollback only knows the current port: the old one must not stay open."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    world.run(["setup", "--port", "51999"])
    assert "51999/udp" in world.kernel.ufw and "51820/udp" not in world.kernel.ufw
    world.run(["rollback"])
    assert world.kernel.ufw == set()


def test_a_port_another_tool_opened_in_ufw_is_never_closed(world, monkeypatch):
    """Found on bossk: tunnel-puck's link had 51821 open; setup --port 51821 then back
    closed its rule as wgt's. One ufw already allows (not ours) is left as it is."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.kernel.ufw.add("51821/udp")          # tunnel-puck's
    world.run(["setup"])
    world.run(["setup", "--port", "51821"])
    world.run(["setup", "--port", "51820"])
    assert "51821/udp" in world.kernel.ufw and "51820/udp" in world.kernel.ufw
    world.run(["rollback"])
    assert world.kernel.ufw == {"51821/udp"}


@pytest.mark.parametrize("legacy", [False, True])
def test_a_new_port_stopped_anywhere_still_closes_the_old_one(tmp_path, monkeypatch, legacy):
    """Setup saves the new WG_PORT before it opens ufw: a re-run must still close the old port,
    also on a server set up before UFW_PORTS was recorded (<legacy>)."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))

    def ready(name):
        w = World(tmp_path / name, monkeypatch)
        w.kernel.ufw_active = True
        w.run(["setup"])
        if legacy:
            system.write_private(w.paths.state, store.state_unset(store.read_text(w.paths.state), "UFW_PORTS"))
        return w
    counting = ready("count")
    counting.run(["setup", "--port", "51999"])
    total = counting.host.steps
    assert total > 0
    for die_at in range(1, total + 1):
        w = ready(str(die_at))
        with pytest.raises(Died):
            w.run(["setup", "--port", "51999"], die_at=die_at)
        w.run(["setup", "--port", "51999"])
        assert "51820/udp" not in w.kernel.ufw, f"killed at step {die_at}"
        w.run(["rollback"])
        assert w.kernel.ufw == set(), f"killed at step {die_at}"


def test_only_setup_closes_the_old_port(world, monkeypatch):
    """A setup that stopped after saving --port leaves wg0 on the old port: a jump
    added meanwhile mustn't close it in ufw (wg0's PostUp re-opens it for IPv4 only)."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    text = store.state_set(store.read_text(world.paths.state), "WG_PORT", "51999")
    system.write_private(world.paths.state, text)   # saved, not yet moved: wg0 is still on 51820
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"]))
    assert "51820/udp" in world.kernel.ufw
    assert store.state_get(store.load(world.paths).state, "UFW_PORTS") == "51820 51999"
    world.run(["setup"])
    assert "51999/udp" in world.kernel.ufw and "51820/udp" not in world.kernel.ufw


def test_going_back_to_the_old_port_closes_the_one_a_jump_opened(world, monkeypatch):
    """After a setup that stopped once it saved --port, a jump add opens the new port too:
    setup back on the old port must close it, or no rollback ever would."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    text = store.state_set(store.read_text(world.paths.state), "WG_PORT", "51999")
    system.write_private(world.paths.state, text)
    world.run(world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"]))
    assert "51999/udp" in world.kernel.ufw
    world.run(["setup", "--port", "51820"])
    assert "51820/udp" in world.kernel.ufw and "51999/udp" not in world.kernel.ufw
    world.run(["rollback"])
    assert world.kernel.ufw == set()


def test_two_stopped_port_changes_then_setup_closes_every_port_jumps_opened(world, monkeypatch):
    """Each stopped --port leaves a port a jump add opens: setup closes all of them, not just the last."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    world.kernel.ufw_active = True
    world.run(["setup"])
    for port, code in (("51999", "lon-gb"), ("52000", "ber-de")):
        text = store.state_set(store.read_text(world.paths.state), "WG_PORT", port)
        system.write_private(world.paths.state, text)   # a setup --port that stopped after saving
        world.run(world.words(["jump", "add", code, "JUMPFILE", "--label", code]))
    assert {"51820/udp", "51999/udp", "52000/udp"} <= world.kernel.ufw
    world.run(["setup", "--port", "51820"])
    assert "51820/udp" in world.kernel.ufw and not {"51999/udp", "52000/udp"} & world.kernel.ufw
    world.run(["rollback"])
    assert world.kernel.ufw == set()


def test_a_first_setup_stopped_anywhere_leaves_nothing_open_after_rollback(tmp_path, monkeypatch):
    """UFW and the port are recorded before ufw opens it: rollback closes what a stopped setup opened."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/sbin/ufw")
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    counting = World(tmp_path / "count", monkeypatch)
    counting.kernel.ufw_active = True
    counting.run(["setup"])
    for die_at in range(1, counting.host.steps + 1):
        w = World(tmp_path / str(die_at), monkeypatch)
        w.kernel.ufw_active = True
        with pytest.raises(Died):
            w.run(["setup"], die_at=die_at)
        w.run(["rollback"])
        assert w.kernel.ufw == set(), f"killed at step {die_at}"


def test_a_new_server_name_reaches_every_config_header(world):
    """wgt-ctl reads the server's name from that line: after --name it names the new one."""
    world.run(["setup", "--name", "other"])
    for c in store.load(world.paths).clients:
        text = store.read_text(world.paths.client_conf("other", c.name)) or ""
        assert text.startswith(f"# wireguard-tools client: {c.name} on other\n"), c.name


def test_killed_during_a_server_rename_a_rerun_moves_every_config(tmp_path, monkeypatch):
    """setup saves the new name before it moves the configs: the re-run, whose saved name
    is the new one by then, must still find the ones left under the name before."""
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    argv = ["setup", "--name", "other"]
    total = steps_of(tmp_path, monkeypatch, argv)
    for die_at in range(1, total + 1):
        w = World(tmp_path / str(die_at), monkeypatch)
        with pytest.raises(Died):
            w.run(argv, die_at=die_at)
        w.run(argv)
        for c in store.load(w.paths).clients:
            text = store.read_text(w.paths.client_conf("other", c.name)) or ""
            assert text.startswith(f"# wireguard-tools client: {c.name} on other\n"), f"killed at {die_at}: {c.name}"
        left = [f for f in os.listdir(w.paths.client_dir) if not f.startswith("other.")]
        assert left == [], f"killed at step {die_at}"


def test_the_jump_watchdog_runs_only_while_there_are_jumps(world):
    world.run(["setup"])
    timer = os.path.join(world.paths.systemd_dir, f"{EXIT_WATCHDOG}.timer")
    assert os.path.exists(timer)
    add_again = world.words(["jump", "add", "lon-gb", "JUMPFILE", "--label", "London"])
    for e in store.load(world.paths).exits:
        world.free_the_jump(e.code)
        world.run(["jump", "remove", e.code])
    assert not os.path.exists(timer)
    world.run(add_again)
    assert os.path.exists(timer)


def test_setup_with_a_new_port_and_subnet_leaves_nothing_of_the_old(world):
    """wg0 stops with its old config first, or its PostDown wouldn't remove the old rules."""
    world.run(["setup"])
    world.run(["setup", "--port", "51999", "--subnet", "10.77.0.0/24"])
    assert world.problems() == []
    assert not any("10.8.0" in str(x) or "10.2.10" in str(x) for x in (world.kernel.rules, world.kernel.routes))
    assert not [r for rows in world.kernel.chains.values() for r in rows if "--dport 51820" in r]


def test_a_stopped_first_setup_doesnt_count_as_set_up(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "atomic_write", _ticking(system.atomic_write))
    done = False
    for die_at in range(1, 400):
        w = World(tmp_path / str(die_at), monkeypatch)
        ops_state = store.read_text(w.paths.state) or ""
        system.atomic_write.__wrapped__(w.paths.state, store.state_unset(ops_state, "WARP"), 0o600)
        try:
            w.run(["setup"], die_at=die_at)
        except Died:
            if ops_is_set_up_quiet(w):   # only with everything in place
                last = os.path.join(w.paths.systemd_dir, f"{ALL_WATCHDOGS[2]}.timer")
                assert os.path.exists(last) and "wg0" in w.kernel.links, f"killed at step {die_at}"
            continue
        done = True
        assert ops_is_set_up_quiet(w)
        break
    assert done


def ops_is_set_up_quiet(world):
    world.host = None
    return world.run(["status"], fn=ops.is_set_up)


def test_a_patched_client_config_is_what_a_fresh_one_would_be(world):
    """setup patches configs line by line, render writes them whole: they must agree."""
    world.run(["client", "add", "zed", "--warp", "off"])
    world.run(["setup", "--warp-mtu", "1400", "--mtu", "1300", "--dns", "9.9.9.9", "--endpoint", "vpn.example.com",
               "--port", "51999"])

    def compare(ctx):
        c = ctx.snap.client("zed")
        path = ctx.paths.client_conf(ctx.cfg.SERVER_NAME, "zed")
        text = store.read_text(path)
        key = re.search(r"PrivateKey = (\S+)", text).group(1)
        fresh = render.render_client_conf(ctx.cfg, ctx.snap, "zed", c.ip, key, "SERVERPUB=",
                                          store.read_text(ctx.paths.psk("zed")).strip(),
                                          ctx.cfg.ENDPOINT, c.allowed or "0.0.0.0/0, ::/0")
        strip = lambda s: [x for x in s.splitlines() if not x.startswith("PublicKey")]   # noqa: E731
        assert [x for x in strip(text) if x not in strip(fresh)] == []
        assert [x for x in strip(fresh) if x not in strip(text)] == []
    world.run(["setup"], fn=compare)


@pytest.mark.parametrize("key,flag,value", [("WG_DNS", "--dns", "9.9.9.9"), ("WG_MTU", "--mtu", "1300"),
                                            ("WG_PORT", "--port", "51999"), ("ENDPOINT", "--endpoint", "vpn.x.com"),
                                            ("SERVER_NAME", "--name", "other"),
                                            ("WG_SUBNET", "--subnet", "10.77.0.0/24")])
def test_a_setting_devices_hold_says_they_need_new_configs(world, key, flag, value):
    def told(ctx):
        return checks.settings_table(ctx).changes_client_configs
    assert world.run(["setup", flag, value, "--warp-mtu", "1400"], fn=told), key


def test_backup_then_purge_then_restore_brings_the_same_server_back(world, monkeypatch):
    """The whole way, through real tar."""
    world.run(["setup"])
    with open(world.paths.state, "a") as f:
        f.write("UFW=1\n")
    before = {n: store.read_text(p) for n, p in (("clients", world.paths.client_db), ("key", world.paths.server_key),
                                                 ("exits", world.paths.exit_db), ("devices", world.paths.device_db))}
    world.run(["backup"])
    archive = next(os.path.join(world.paths.backup_dir, f) for f in os.listdir(world.paths.backup_dir)
                   if f.endswith(".tar.gz"))
    kept = os.path.join(world.tmp, "kept.tar.gz")
    shutil.copy(archive, kept)
    world.run(["rollback", "--purge"])
    assert not os.path.exists(world.paths.client_db)

    class Exec(Exception):
        pass

    def no_exec(path, args):
        assert "setup" in args
        raise Exec
    monkeypatch.setattr(os, "execv", no_exec)
    os.makedirs(world.paths.wg_dir, exist_ok=True)
    with pytest.raises(Exec):
        world.run(["restore", kept])
    state = store.load(world.paths).state
    for gone in ("UFW", "SETUP_DONE", "WARP", "DEFAULT_ROUTE"):
        assert not store.state_get(state, gone), gone
    assert not ops_is_set_up(world)
    world.run(["setup"])
    assert ops_is_set_up(world)
    for name, path in (("clients", world.paths.client_db), ("key", world.paths.server_key),
                       ("exits", world.paths.exit_db), ("devices", world.paths.device_db)):
        assert store.read_text(path) == before[name], name
    assert world.problems() == []



def test_an_older_servers_backup_leaves_it_alone_and_restores_on_8(world, monkeypatch):
    """Through real tar: a server set up before numbers (no SERVER_NUMBER saved) backs up
    without its live state changing; the archive says old-8, and a restore comes back on 8."""
    world.run(["setup"])
    state = store.read_text(world.paths.state)
    with open(world.paths.state, "w") as f:
        f.write(store.state_unset(state, "SERVER_NUMBER"))
    live = Path(world.paths.state).read_bytes()
    world.run(["backup"])
    assert Path(world.paths.state).read_bytes() == live
    archive = next(os.path.join(world.paths.backup_dir, f) for f in os.listdir(world.paths.backup_dir)
                   if f.endswith(".tar.gz"))
    assert os.stat(archive).st_mode & 0o777 == 0o600
    members = backup.check_archive(archive, world.paths)
    assert world.paths.client_db in members and world.paths.server_key in members
    kept = os.path.join(world.tmp, "kept.tar.gz")
    shutil.copy(archive, kept)
    world.run(["rollback", "--purge"])

    class Exec(Exception):
        pass
    monkeypatch.setattr(os, "execv", lambda path, args: (_ for _ in ()).throw(Exec()))
    os.makedirs(world.paths.wg_dir, exist_ok=True)
    with pytest.raises(Exec):
        world.run(["restore", kept])
    assert store.state_get(store.load(world.paths).state, "SERVER_NUMBER") == OLD_NUMBER

def test_a_restore_stopped_after_extracting_leaves_none_of_the_old_hosts_state(world, monkeypatch):
    """The state goes in last, cleaned, in one write: stopped before it, the archive's
    SETUP_DONE, DEFAULT_ROUTE, PUB_IF and UFW aren't here for rollback or setup to act on."""
    world.run(["setup"])
    with open(world.paths.state, "a") as f:
        f.write("UFW=1\n")
    world.run(["backup"])
    archive = next(os.path.join(world.paths.backup_dir, f) for f in os.listdir(world.paths.backup_dir)
                   if f.endswith(".tar.gz"))
    kept = os.path.join(world.tmp, "kept.tar.gz")
    shutil.copy(archive, kept)
    world.run(["rollback", "--purge"])
    os.makedirs(world.paths.wg_dir, exist_ok=True)

    class Stopped(Exception):
        pass

    def stop(path, content, mode):   # the first write after tar extracts, whichever it is
        raise Stopped
    monkeypatch.setattr(system, "atomic_write", stop)
    with pytest.raises(Stopped):
        world.run(["restore", kept])
    assert os.path.exists(world.paths.client_db)   # the rest was extracted
    state = store.read_text(world.paths.state) or ""
    for gone in ("UFW", "SETUP_DONE", "DEFAULT_ROUTE", "PUB_IF"):
        assert not store.state_get(state, gone), gone


def test_a_restored_server_looks_up_its_own_location(world, monkeypatch):
    """The city is the old machine's: setup looks up the new one's, unless restore is told."""
    world.run(["setup", "--location", "Atlanta"])
    world.run(["backup"])
    archive = next(os.path.join(world.paths.backup_dir, f) for f in os.listdir(world.paths.backup_dir)
                   if f.endswith(".tar.gz"))
    kept = os.path.join(world.tmp, "kept.tar.gz")
    shutil.copy(archive, kept)
    execs = []
    monkeypatch.setattr(os, "execv", lambda path, args: execs.append(args))
    for told, want in (([], None), (["--location", "Paris"], "Paris")):
        world.run(["rollback", "--purge"])
        world.run(["restore", kept, *told])
        assert not store.state_get(store.load(world.paths).state, "LOCATION")   # not Atlanta's
        handed = execs.pop()
        world.run(handed[handed.index("setup"):])   # the setup restore hands over to
        assert (store.state_get(store.load(world.paths).state, "LOCATION") or None) == want


def test_a_restore_stopped_after_extracting_finishes_when_run_again(world, monkeypatch):
    """Its databases are the archive's: they don't mix with it, so a re-run finishes
    (one that differs from the archive's still stops it)."""
    world.run(["setup"])
    before = store.read_text(world.paths.client_db)
    world.run(["backup"])
    archive = next(os.path.join(world.paths.backup_dir, f) for f in os.listdir(world.paths.backup_dir)
                   if f.endswith(".tar.gz"))
    kept = os.path.join(world.tmp, "kept.tar.gz")
    shutil.copy(archive, kept)
    world.run(["rollback", "--purge"])
    os.makedirs(world.paths.wg_dir, exist_ok=True)

    class Stopped(Exception):
        pass

    real_write = system.atomic_write

    def stop(path, content, mode):
        raise Stopped
    monkeypatch.setattr(system, "atomic_write", stop)
    with pytest.raises(Stopped):
        world.run(["restore", kept])
    monkeypatch.setattr(system, "atomic_write", real_write)
    assert not os.path.exists(world.paths.backup_map)   # this server's own record, not the archive's

    class Exec(Exception):
        pass

    def no_exec(path, args):
        raise Exec
    monkeypatch.setattr(os, "execv", no_exec)
    with pytest.raises(Exec):
        world.run(["restore", kept])
    world.run(["setup"])
    assert ops_is_set_up(world)
    assert store.read_text(world.paths.client_db) == before
    assert world.problems() == []
    with open(world.paths.disabled_db, "a") as f:
        f.write("mbp-1\n")   # not the archive's: a re-run must still refuse it
    world.run(["rollback"])
    with pytest.raises(WgtError, match="would mix with the archive"):
        world.run(["restore", kept])


def test_a_server_without_its_state_makes_no_archive(world, monkeypatch):
    """Purged, or a restore stopped before the state: no restore takes such an archive, and
    as the newest it would be the one `wgt-ctl move` (run again after stopping) restores."""
    world.run(["setup"])
    world.run(["backup"])

    def archives():
        return sorted(f for f in os.listdir(world.paths.backup_dir) if f.endswith(".tar.gz"))
    kept = archives()
    world.run(["rollback", "--purge"])
    os.makedirs(world.paths.wg_dir, exist_ok=True)
    with pytest.raises(WgtError, match="nothing to back up"):
        world.run(["backup"])
    assert archives() == kept


def test_every_firewall_rule_going_missing_is_noticed(world):
    def wanted(ctx):
        return rules.ipt_rules(ctx.cfg, ctx.pub_if, ctx.snap.exits)
    for cmd, table, chain, rule in world.run(["status"], fn=wanted):
        rows = world.kernel.chains[(cmd, table, chain)]
        at = rows.index(rule)
        del rows[at]
        assert world.run(["status"], fn=lambda ctx: checks.Tests(ctx).wg0_drift()), rule
        rows.insert(at, rule)


def test_wgt_test_fails_when_a_firewall_rule_is_missing(world):
    def wanted(ctx):
        return rules.ipt_rules(ctx.cfg, ctx.pub_if, ctx.snap.exits)[0]

    def failures(ctx):
        seen = []
        checks.Tests(ctx, results.Results(out=seen.append)).run("all")
        return [line for line in seen if "FAIL" in line]
    cmd, table, chain, rule = world.run(["status"], fn=wanted)
    without = len(world.run(["status"], fn=failures))
    world.kernel.chains[(cmd, table, chain)].remove(rule)
    assert len(world.run(["status"], fn=failures)) > without


def test_status_and_log_cover_every_watchdog(world, capsys):
    world.run(["setup"])
    assert set(world.run(["status"], fn=checks.watchdogs)) == set(ALL_WATCHDOGS)


# --- found by a review: what a real server's timing or a bad word can do ---

@pytest.mark.parametrize("word", ["..", ".", "", "../..", "/etc", "par-fr/../.."])
@pytest.mark.parametrize("command", [["jump", "remove"], ["exit", "remove"], ["client", "remove"], ["client", "rotate"],
                                     ["client", "disable"], ["client", "enable"], ["device", "rename"],
                                     ["warp", "rotate"]])
def test_a_bad_name_deletes_nothing(world, monkeypatch, command, word):
    """`jump remove ..` emptied /etc/wireguard without asking: the word named a directory."""
    def asked(ctx, question, default_yes=False):
        raise AssertionError(f"reached a question: {question}")
    monkeypatch.setattr(ops, "confirm", asked)
    before = file_contents(world.paths.wg_dir)
    extra = ["new-name"] if command == ["device", "rename"] else []
    with pytest.raises(WgtError):
        world.run([*command, word, *extra])
    assert file_contents(world.paths.wg_dir) == before


def test_setup_restores_group_access_when_it_restarts_wg0(world):
    """PostUp makes the chains empty; `wgt test` right after must not need the watchdog."""
    world.run(["device", "group", "mbp-1", "server"])
    world.run(["setup", "--port", "51999"])
    assert world.run(["test"], fn=devices.access_wrong) == []


def _postup_lines(world):
    return [line[len("PostUp = "):].replace("%i", "wg0") for line in world.read_conf().splitlines()
            if line.startswith("PostUp = ")]


def test_a_watchdog_during_postup_doesnt_bury_allow_rules(world):
    """Nothing locks a boot's or a manual restart's PostUp. The refusal goes in late, above
    anything already there, and the allow rules below it would do nothing, for good."""
    world.run(["device", "group", "mbp-1", "server"])
    post = _postup_lines(world)
    kernel = Kernel()
    host = Host(kernel, world.paths.wg_dir)
    kernel.links.add("wg0")
    chains_made = max(i for i, line in enumerate(post) if " -N " in line)
    for line in post[:chains_made + 1]:
        host.shell_line(line)
    world.kernel = kernel
    world.run(["watchdog"], fn=devices.sync)
    assert not [r for r in kernel.chains[("iptables", "filter", "WGT-SERVER")] if r.startswith("-s ")]
    for line in post[chains_made + 1:]:
        host.shell_line(line)
    world.run(["watchdog"], fn=devices.sync)
    rules_now = kernel.chains[("iptables", "filter", "WGT-SERVER")]
    assert rules_now.index(next(r for r in rules_now if r.startswith("-s "))) \
        < rules_now.index(next(r for r in rules_now if "-j REJECT" in r))
    assert world.run(["test"], fn=devices.access_wrong) == []


def test_allow_rules_already_below_the_refusal_are_noticed_and_moved(world):
    world.run(["device", "group", "mbp-1", "server"])
    chain = world.kernel.chains[("iptables", "filter", "WGT-SERVER")]
    allowed = [r for r in chain if r.startswith("-s ")]
    assert allowed
    chain[:] = [r for r in chain if not r.startswith("-s ")] + allowed
    assert any("below its refusal" in w for w in world.run(["test"], fn=devices.access_wrong))
    world.run(["watchdog"], fn=devices.sync)
    assert world.run(["test"], fn=devices.access_wrong) == []
    assert chain.index(allowed[0]) < next(i for i, r in enumerate(chain) if "-j REJECT" in r)


@pytest.mark.parametrize("failing", ["enable", "restart"])
def test_setup_still_finishes_if_warps_unit_wont_start(world, monkeypatch, failing):
    """The README's promise: plain configs work without WARP."""
    real = Host._answer

    def answer(self, args, input):
        if list(args[:2]) == ["systemctl", failing] and "wg-quick@warp" in args:
            return 1, ""
        return real(self, args, input)
    monkeypatch.setattr(Host, "_answer", answer)
    if failing == "enable":
        world.kernel.links.discard("warp")
    world.run(["setup"])
    assert "wg0" in world.kernel.links
    assert store.state_get(store.read_text(world.paths.state), "SETUP_DONE") == "1"


@pytest.mark.parametrize("flags,question", [(["--port", "51999"], "Restart"),   # --name alone needs no restart
                                            (["--subnet", "10.77.0.0/24"], "Restart"),
                                            (["--new-server-keys"], "Restart"),
                                            (["--port", "51999", "--endpoint", "vpn.x.com"], "Restart"),
                                            (["--new-server-keys", "--subnet", "10.77.0.0/24"], "Move the configs")])
def test_no_to_the_restart_changes_neither_the_settings_nor_the_configs(world, monkeypatch, flags, question):
    """Asked before they're written: after a no (to the restart, or to the subnet move after
    it), what devices get still matches the running wg0 (the server's key included: new
    configs would carry a public key wg0 doesn't run)."""
    world.run(["setup"])

    def configs():
        d = world.paths.client_dir
        return {f: open(os.path.join(d, f)).read() for f in sorted(os.listdir(d))}
    state, db, before = store.read_text(world.paths.state), store.read_text(world.paths.client_db), configs()
    keys = [store.read_text(p) for p in (world.paths.server_key, world.paths.server_pub)]

    def no(ctx, asked, default_yes=False):
        if question in asked:
            raise WgtError("aborted")
    monkeypatch.setattr(ops, "confirm", no)
    with pytest.raises(WgtError):
        world.run(["setup", *flags])
    assert configs() == before
    assert store.read_text(world.paths.client_db) == db
    assert [store.read_text(p) for p in (world.paths.server_key, world.paths.server_pub)] == keys
    for k in ("WG_PORT", "WG_SUBNET", "SERVER_NAME", "ENDPOINT"):
        assert store.state_get(store.read_text(world.paths.state), k) == store.state_get(state, k)
    assert "wg0" in world.kernel.links


def test_no_to_restarting_warp_leaves_warp_conf_as_warp_runs_it(world, monkeypatch):
    """Asked before warp.conf is written: written first, a re-run would find it unchanged
    and never restart warp onto it."""
    world.run(["setup"])
    conf = world.paths.wg("warp.conf")
    before = store.read_text(conf)

    def no(ctx, question, default_yes=False):
        if "Restart warp" in question:
            raise WgtError("aborted")
    monkeypatch.setattr(ops, "confirm", no)
    with pytest.raises(WgtError):
        world.run(["setup", "--warp-mtu", "1300"])
    assert store.read_text(conf) == before
    monkeypatch.setattr(ops, "confirm", lambda ctx, question, default_yes=False: None)
    world.run(["setup", "--warp-mtu", "1300"])   # a yes on the re-run applies it
    assert "MTU = 1300" in (store.read_text(conf) or "")


def test_answering_no_about_warp_still_stops_setup(world, monkeypatch):
    world.kernel.links.discard("warp")

    def no(ctx, question, default_yes=False):
        if "warp" in question:
            raise WgtError("aborted")
    monkeypatch.setattr(ops, "confirm", no)
    with pytest.raises(WgtError):
        world.run(["setup"])


def test_setup_keeps_going_if_a_jump_wont_restart(world, monkeypatch):
    real = Host._answer

    def answer(self, args, input):
        if list(args[:2]) == ["systemctl", "restart"] and any("par-fr" in a for a in args):
            return 1, ""
        return real(self, args, input)
    monkeypatch.setattr(Host, "_answer", answer)
    monkeypatch.setattr(exits, "any_up", lambda ctx, e: True)
    world.run(["setup"])
    assert store.state_get(store.read_text(world.paths.state), "SETUP_DONE") == "1"
    assert os.path.exists(world.paths.unit_file(f"{EXIT_WATCHDOG}.timer"))


def test_removing_a_jump_removes_its_rotated_account_copies(world):
    world.free_the_jump("par-fr")
    world.run(["warp", "rotate", "par-fr"])
    world.run(["jump", "remove", "par-fr"])
    left = [os.path.join(d, f) for d, _, names in os.walk(world.paths.backup_dir) for f in names]
    assert not [path for path in left if "par-fr" in path], left


def test_a_restored_subnet_is_checked_against_this_hosts_routes(world):
    """Saved in the archive, so it isn't new to the settings, but it is to the machine."""
    def check(ctx):
        ctx.facts.routes4 = f"{ctx.cfg.WG_SUBNET} dev ens4 proto kernel scope link src 10.0.0.9\n"
        server.refuse_routed_subnet(ctx)
    world.run(["setup"], fn=check)      # wg0 is up: the route is its own business
    Host(world.kernel, world.paths.wg_dir).wg0_down(world.read_conf())
    with pytest.raises(WgtError, match="already routes"):
        world.run(["setup"], fn=check)


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_nothing_interrupts_setup_between_wg0s_stop_and_start(world, monkeypatch, sig):
    conf = world.paths.wg("wg0.conf")
    with open(conf) as f:
        text = f.read()
    with open(conf, "w") as f:
        f.write(text.replace("ListenPort", "MTU = 1\nListenPort"))
    during, real = [], Host._exec

    def watching(self, args, check, input=None, capture=False):
        if list(args[:2]) == ["systemctl", "stop"] and "wg-quick@wg0" in args:
            during.append(signal.getsignal(sig))
        return real(self, args, check, input, capture)
    monkeypatch.setattr(Host, "_exec", watching)
    before = signal.getsignal(sig)
    world.run(["setup"])
    assert during == [signal.SIG_IGN]
    assert signal.getsignal(sig) == before


# --- wgt debug ---

def test_debug_shows_what_setup_wrote(world, capsys):
    """tools/render-diff.sh trusts wgt debug to say what the next setup would write."""
    world.run(["setup"])
    capsys.readouterr()
    world.run(["debug"])
    shown = dict(re.findall(r"(?ms)^=== (\S+)\n(.*?)(?=^=== |\Z)", capsys.readouterr().out))
    p, ctx = world.paths, world.run(["status"], fn=lambda c: c)
    written = {"wg0": ctx.cfg.wg_conf, "warp": ctx.cfg.warp_conf, "sysctl": p.sysctl_file, "dropin": ctx.cfg.dropin}
    for e in ctx.snap.exits:
        written.update({e.px: p.px_conf(e.code), e.wx: p.wx_conf(e.code)})
    for w in ALL_WATCHDOGS:
        if w != EXIT_WATCHDOG or ctx.snap.exits:
            written.update({f"{w}.service": p.unit_file(f"{w}.service"), f"{w}.timer": p.unit_file(f"{w}.timer")})
    for piece, path in written.items():
        assert shown[piece] == system.redact(store.read_text(path) or ""), piece


def test_wg0_running_without_its_rules_is_restarted_by_the_device_watchdog(world):
    """systemd-networkd removes rules and routes it didn't make when it restarts (an
    upgrade restarted it on ig88): warp.* and jump configs then left straight out. The
    device watchdog restarts wg0 to put them back, once in RULES_RESTART_GAP."""
    world.run(["setup"])
    world.run(["watchdog", "devices"])
    assert not any("restart wg-quick@wg0" in c for c in world.host.calls)   # healthy: left alone
    world.kernel.rules.clear()   # what networkd's restart did
    world.run(["watchdog", "devices"])
    assert "systemctl restart wg-quick@wg0" in world.host.calls
    assert world.problems() == []
    world.kernel.rules.clear()   # again at once: not a restart every run
    world.run(["watchdog", "devices"])
    assert not any("restart wg-quick@wg0" in c for c in world.host.calls)
    os.remove(world.paths.rules_marker)
    world.run(["watchdog", "devices"])
    assert "systemctl restart wg-quick@wg0" in world.host.calls and world.problems() == []


def test_setup_keeps_networkd_off_wg0s_rules_and_rollback_takes_it_back(world):
    old = os.umask(0o077)   # as wgt runs (cli.main)
    try:
        world.run(["setup"])
    finally:
        os.umask(old)
    text = store.read_text(world.paths.networkd_file) or ""
    assert "ManageForeignRoutingPolicyRules=no" in text and "ManageForeignRoutes=no" in text
    # networkd runs as systemd-network: a folder made under wgt's umask (0700) hides the file from it
    assert os.stat(os.path.dirname(world.paths.networkd_file)).st_mode & 0o777 == 0o755
    assert os.stat(world.paths.networkd_file).st_mode & 0o777 == 0o644
    world.run(["rollback"])
    assert not os.path.exists(world.paths.networkd_file)


def test_a_rotate_leaves_no_copy_of_the_old_keys(world):
    import glob
    world.run(["client", "add", "rot1", "--warp", "off"])
    conf = next(p for p in glob.glob(os.path.join(world.paths.client_dir, "*.conf")) if p.endswith("rot1.conf"))
    with open(conf) as f:
        key = next(line for line in f.read().splitlines() if line.startswith("PrivateKey"))
    world.run(["client", "rotate", "rot1"])
    for d, _, names in os.walk(world.paths.backup_dir):
        for n in names:
            with open(os.path.join(d, n), errors="replace") as f:
                assert key not in f.read(), os.path.join(d, n)


def test_a_name_that_differs_only_in_case_is_refused(world):
    world.run(["client", "add", "casey", "--warp", "off"])
    with pytest.raises(WgtError, match="only in case"):
        world.run(["client", "add", "Casey", "--warp", "off"])
    with pytest.raises(WgtError, match="only in case"):
        world.run(["client", "add", "warp.CASEY"])


def test_a_routes_only_jump_has_no_warp_to_rotate(world):
    world.run(world.words(["jump", "add", "lan", "JUMPFILE", "--routes", "10.20.30.0/24"]))
    with pytest.raises(WgtError, match="routes-only"):
        world.run(["warp", "rotate", "lan"])
