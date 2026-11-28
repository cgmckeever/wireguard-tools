"""The exit and WARP watchdogs' decisions, with a fake runner standing in for
wg, ip and systemctl."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wgt import cli, watchdog
from wgt.const import EXIT_WATCHDOG, WARP_WATCHDOG, WATCHDOGS

NOW = int(time.time())


@pytest.fixture
def make(make_ctx):
    """A watchdog's Ctx: no command defaults, no IPv6; the runner answers <answers>.
    "Now" is NOW, which the answers' handshake ages count from: on the real clock a
    slow full run would age a "5s ago" handshake past WATCHDOG_STALE."""
    def build(answers):
        ctx = make_ctx(bare=True, has_ipv6=False, answers=answers)
        ctx.clock = lambda: NOW
        return ctx
    return build


def pub(ctx, name):
    return ctx.snap.client(name).pub


DOWN = (1, "")   # `ip link show dev X` fails: no such interface
UP = (0, "")


def test_brings_up_city_with_active_client(make):
    ctx = make({"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 30}\n")
    watchdog.run_exits(ctx)
    calls = ctx.runner.calls
    assert "systemctl restart wg-quick@px-par-fr wg-quick@wx-par-fr" in calls
    assert not any("nyc-us" in c and c.startswith("systemctl") for c in calls)
    assert any("jump par-fr: a client is active; brought up" in c for c in calls)


def test_takes_down_idle_city(make):
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 400}\n")
    watchdog.run_exits(ctx)
    assert "systemctl stop wg-quick@wx-par-fr wg-quick@px-par-fr" in ctx.runner.calls


def test_a_wg0_restart_doesnt_take_a_busy_jump_down(make):
    """Right after wg0 restarts every peer reads "never": the saved handshakes keep the
    jump its users."""
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t0\n")
    with open(ctx.paths.handshake_db, "w") as f:
        f.write(f"{pub(ctx, 'warp.par-fr.mbp-1')} {NOW - 30}\n")
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl stop") and "par-fr" in c for c in ctx.runner.calls)


def test_disabled_client_doesnt_keep_city_up(make):
    ctx = make({"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.tv')}\t{NOW - 5}\n")
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl restart") for c in ctx.runner.calls)


def test_hold_file_skips_city(make):
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    open(os.path.join(ctx.paths.run_dir, f"{EXIT_WATCHDOG}.par-fr.hold"), "w").close()
    watchdog.run_exits(ctx)
    assert not any("par-fr" in c and c.startswith("systemctl") for c in ctx.runner.calls)


def test_stale_city_new_port_then_restart(make):
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN,
                "wg show wx-par-fr latest-handshakes": (0, f"K\t{NOW - 900}\n"),
                "wg show px-par-fr latest-handshakes": (0, f"K\t{NOW - 5}\n")})   # the jump itself is fine
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 10}\n")
    watchdog.run_exits(ctx)
    assert "wg set wx-par-fr listen-port 0" in ctx.runner.calls
    started = os.path.join(ctx.paths.run_dir, f"{EXIT_WATCHDOG}.par-fr")
    Path(started).write_text(str(NOW - 600))    # the new port didn't help for a while
    watchdog.run_exits(ctx)
    assert "systemctl restart wg-quick@wx-par-fr" in ctx.runner.calls   # its WARP alone: the jump is fine


def test_dead_jump_restarts_whole(make):
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN,
                "wg show wx-par-fr latest-handshakes": (0, f"K\t{NOW - 900}\n"),
                "wg show px-par-fr latest-handshakes": (0, f"K\t{NOW - 900}\n")})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 10}\n")
    watchdog.run_exits(ctx)
    assert "systemctl restart wg-quick@px-par-fr wg-quick@wx-par-fr" in ctx.runner.calls


def test_skips_while_locked(make):
    import fcntl
    ctx = make({"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW}\n")
    fd = os.open(ctx.paths.lock_file, os.O_WRONLY | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        watchdog.run_exits(ctx)
    finally:
        os.close(fd)
    assert ctx.runner.calls == []


def test_warp_watchdog_acts_on_second_stale_run(make):
    ctx = make({"ip link show dev warp": UP, "wg show warp latest-handshakes": (0, f"K\t{NOW - 900}\n"),
                "wg show warp listen-port": (0, "40000\n")})
    watchdog.run_warp(ctx)
    assert "wg set warp listen-port 0" not in ctx.runner.calls
    assert os.path.exists(os.path.join(ctx.paths.run_dir, WARP_WATCHDOG))
    watchdog.run_warp(ctx)
    assert "wg set warp listen-port 0" in ctx.runner.calls


def test_watchdog_error_is_logged_not_raised(make, monkeypatch):
    from wgt import watchdog as wd

    def boom(ctx):
        raise ValueError("bad wg output")
    monkeypatch.setattr(wd, "run_exits", boom)
    monkeypatch.setenv("WGT_SKIP_PREFLIGHT", "1")
    ctx = make({})
    monkeypatch.setattr(cli, "load", lambda args, env=None, facts=None: ctx)
    logged = []
    from wgt import system
    monkeypatch.setattr(system, "journal", lambda runner, tag, msg: logged.append((tag, msg)))
    assert cli.main(["watchdog", "exits"]) == 1
    assert ("wg-tools-exit-watchdog-error", "error: ValueError: bad wg output") in logged


@pytest.mark.parametrize("active,px,wx,started,wx_hs,port_tried,want", [
    (True, False, False, 0, 0, False, watchdog.UP),              # a client connects: bring it up
    (True, True, False, 0, 0, False, watchdog.UP),               # half up: bring it up properly
    (True, True, True, NOW - 5, 0, False, None),                 # just started: give WARP time
    (True, True, True, NOW - 999, NOW - 5, False, None),         # healthy
    (True, True, True, NOW - 999, NOW - 999, False, watchdog.NEW_PORT),   # WARP silent: new port first
    (True, True, True, NOW - 999, NOW - 999, True, watchdog.RESTART),     # still silent after that: restart
    (False, True, True, NOW - 999, NOW - 5, False, watchdog.DOWN),        # idle: take it down
    (False, False, True, 0, 0, False, watchdog.DOWN),            # idle and half up: still down
    (False, False, False, 0, 0, False, None),                    # idle and down: nothing to do
])
def test_decide(active, px, wx, started, wx_hs, port_tried, want):
    assert watchdog.decide(active, px, wx, NOW, started, wx_hs, port_tried) == want


def test_warp_off_jump_client_needs_only_the_jump_tunnel(make):
    """nyc-us.phone has WARP off: its jump comes up without the jump's WARP."""
    ctx = make({"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'nyc-us.phone')}\t{NOW - 30}\n")
    watchdog.run_exits(ctx)
    assert "systemctl restart wg-quick@px-nyc-us" in ctx.runner.calls
    assert not any("wx-nyc-us" in c and c.startswith("systemctl") for c in ctx.runner.calls)


def test_warp_off_jump_with_dead_warp_left_alone(make):
    """Only WARP-off clients active, jump tunnel up, its WARP down: nothing to do."""
    ctx = make({"ip link show dev px-nyc-us": UP, "ip link show dev wx-nyc-us": DOWN,
                "ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "wg show px-nyc-us latest-handshakes": (0, f"K\t{NOW - 5}\n")})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'nyc-us.phone')}\t{NOW - 30}\n")
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl") for c in ctx.runner.calls)


def test_a_warp_no_active_client_needs_is_stopped_alone(make):
    """Only WARP-off clients active, the jump's WARP left up: it stops, the jump tunnel stays."""
    ctx = make({"ip link show dev px-nyc-us": UP, "ip link show dev wx-nyc-us": UP,
                "ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "wg show px-nyc-us latest-handshakes": (0, f"K\t{NOW - 5}\n")})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'nyc-us.phone')}\t{NOW - 30}\n")
    watchdog.run_exits(ctx)
    calls = ctx.runner.calls
    assert "systemctl stop wg-quick@wx-nyc-us" in calls
    assert not any("px-nyc-us" in c and c.startswith(("systemctl", "ip link del")) for c in calls)
    assert any("jump nyc-us: no active client needs its WARP" in c for c in calls)


def test_decide_without_wx():
    assert watchdog.decide(True, False, False, NOW, 0, 0, False, need_wx=False) == watchdog.UP
    assert watchdog.decide(True, True, False, NOW, 0, 0, False, need_wx=False) is None
    # a WARP left up with no one needing it: stopped alone (the jump tunnel stays)
    assert watchdog.decide(True, True, True, NOW, NOW - 999, 1, True, need_wx=False) == watchdog.WARP_DOWN


def test_probe_keeps_a_jump_tunnel_in_use(make, monkeypatch):
    """`jump test` on a jump whose tunnel carries WARP-off clients: it starts
    the jump's WARP for the check and stops only that again."""
    from wgt import exits
    monkeypatch.setattr(exits, "wait_hs", lambda ctx, ifc, seconds=0: None)
    ctx = make({"ip link show dev px-nyc-us": UP, "ip link show dev wx-nyc-us": DOWN})
    with exits.probing(ctx, ctx.snap.exit("nyc-us")):
        pass
    calls = ctx.runner.calls
    assert "systemctl stop wg-quick@wx-nyc-us" in calls
    assert not any(c.startswith("systemctl stop") and "px-nyc-us" in c for c in calls)


@pytest.mark.parametrize("need_wx,px_hs,wx_hs,port_tried,want", [
    (False, NOW - 999, 0, False, watchdog.RESTART_JUMP),      # WARP-off only: a dead jump is restarted
    (False, NOW - 5, 0, False, watchdog.WARP_DOWN),           # WARP-off only, jump healthy: its WARP stops
    (True, NOW - 999, NOW - 999, False, watchdog.RESTART_JUMP),   # jump dead: restart it, not just WARP
    (True, NOW - 5, NOW - 999, False, watchdog.NEW_PORT),     # jump fine, WARP silent: new port
    (True, NOW - 5, NOW - 999, True, watchdog.RESTART),       # ... then restart WARP alone
])
def test_decide_jump_health(need_wx, px_hs, wx_hs, port_tried, want):
    assert watchdog.decide(True, True, True, NOW, NOW - 999, wx_hs, port_tried, need_wx, px_hs) == want


def test_silent_warp_restarts_only_its_warp(make, tmp_path):
    """par-fr's WARP is silent after a new port but the jump tunnel is fine:
    only wx-par-fr restarts, so WARP-off clients on the jump keep their path."""
    ctx = make({"ip link show dev px-par-fr": UP, "ip link show dev wx-par-fr": UP,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN,
                "wg show px-par-fr latest-handshakes": (0, f"K\t{NOW - 5}\n"),
                "wg show wx-par-fr latest-handshakes": (0, f"K\t{NOW - 999}\n")})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (
        0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 30}\n")
    Path(ctx.paths.exit_marker("par-fr")).write_text(str(NOW - 999))
    Path(ctx.paths.exit_port_marker("par-fr")).write_text("")
    watchdog.run_exits(ctx)
    assert "systemctl restart wg-quick@wx-par-fr" in ctx.runner.calls
    assert not any(c.startswith("systemctl restart") and "px-par-fr" in c for c in ctx.runner.calls)


@pytest.mark.parametrize("trace, kind", [
    ("ip=79.127.134.84\ncolo=CDG\nloc=FR\nwarp=off\n", "PASS"),   # out of the jump, plain
    ("ip=104.28.1.1\ncolo=CDG\nloc=FR\nwarp=on\n", "FAIL"),       # WARP on the plain path
    ("", "FAIL"),                                                  # no answer
])
def test_jump_plain_trace(make_ctx, monkeypatch, trace, kind):
    from wgt import exits, results
    monkeypatch.setattr(time, "sleep", lambda s: None)   # trace retries an empty answer
    ctx = make_ctx(answers={"curl -fsS --max-time 10 --interface px-par-fr*": (0, trace)})
    e = next(x for x in ctx.snap.exits if x.code == "par-fr")
    got = []
    exits.plain_check(ctx, results.Results(out=got.append), e)
    assert got[0].split()[0] == kind


def test_jump_test_one_code(make_ctx, monkeypatch):
    """`jump test <code>` checks that jump alone; an unknown code is refused."""
    from wgt import exits, results
    from wgt.errors import WgtError
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ctx = make_ctx()
    codes = [e.code for e in ctx.snap.exits]
    assert "par-fr" in codes and len(codes) > 1
    got = []
    exits.run_tests(ctx, results.Results(out=got.append), only="par-fr")
    named = [c for c in codes if any(f"jump {c}:" in g for g in got)]
    assert named == ["par-fr"]
    with pytest.raises(WgtError, match="no jump 'nope'"):
        exits.cmd_test(ctx, ["nope"])
    with pytest.raises(WgtError, match="unexpected"):
        exits.cmd_test(ctx, ["par-fr", "extra"])


def test_jump_test_checks_without_the_lock(make_ctx, monkeypatch):
    """The watchdogs skip every run while it's held, and a dead jump's check takes over a
    minute: it's taken only to bring the jump up and to put it back."""
    from wgt import exits, ops
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(exits, "wait_hs", lambda ctx, ifc, seconds=0: None)
    ctx = make_ctx(answers={"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN})
    held, taken = [], []
    real = ops.take_lock

    def take(c):
        taken.append(1)
        real(c)
    monkeypatch.setattr(ops, "take_lock", take)
    monkeypatch.setattr(exits, "tunnel_checks", lambda c, res, e: held.append(c.lock_fd is not None))
    exits.cmd_test(ctx, ["par-fr"])
    assert held == [False] and len(taken) >= 3 and ctx.lock_fd is None


def test_tunnel_test_without_jumps(make_ctx, monkeypatch, tmp_path):
    """Every way out is traced; with no jumps, just the host's two."""
    from wgt import exits
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ctx = make_ctx(case="basic", answers={
        "curl -fsS --max-time 10 --interface warp*": (0, "ip=104.28.1.1\ncolo=ATL\nwarp=on\n"),
        "curl -fsS --max-time 10 https*": (0, "ip=192.0.2.1\nloc=US\nwarp=off\n")})
    got = []
    ctx.out.line = lambda text="": got.append(text)
    assert exits.cmd_tunnel_test(ctx, []) == 0
    rows = [g for g in got if g.strip().startswith(("PASS", "FAIL"))]
    assert len(rows) == 2 and all(r.split()[0] == "PASS" for r in rows)
    assert "plain" in rows[0] and "warp" in rows[1].split()[2]


def test_a_jump_is_not_probed_with_wg0_down(make_ctx, monkeypatch):
    """Without wg0's fwmark rule a jump's WARP goes straight out: no trace may pass as the jump's."""
    from wgt import exits
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ctx = make_ctx(answers={"ip link show dev wg0": (1, ""),
                            "curl -fsS --max-time 10 --interface*": (0, "ip=104.28.1.1\nloc=US\nwarp=on\n"),
                            "curl -fsS --max-time 10 https*": (0, "ip=192.0.2.1\nloc=US\nwarp=off\n")})
    got = []
    ctx.out.line = lambda text="": got.append(text)
    assert exits.cmd_tunnel_test(ctx, []) == 1
    jumps = [g for g in got if "jump:" in g]
    assert jumps and all(g.split()[0] == "FAIL" and "is down" in g for g in jumps)
    assert not any(c.startswith("systemctl restart wg-quick@") for c in ctx.runner.calls)


def test_a_recovered_warp_starts_over_with_a_new_port(make):
    """The port marker means a new port was tried during this silence, not ever."""
    ctx = make({"ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN,
                "wg show px-par-fr latest-handshakes": (0, f"K\t{NOW - 5}\n"),
                "wg show wx-par-fr latest-handshakes": (0, f"K\t{NOW - 5}\n")})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 30}\n")
    marker = Path(ctx.paths.exit_port_marker("par-fr"))
    marker.write_text("")
    watchdog.run_exits(ctx)
    assert not marker.exists()


def test_wg0_gone_leaves_the_jumps_alone(make):
    """No handshakes to read isn't every client idle: wg0 may just be restarting."""
    ctx = make({"ip link show dev wg0": DOWN})
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl") for c in ctx.runner.calls)


def test_a_dry_run_watchdog_changes_nothing(make):
    ctx = make({"ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "ip link show dev px-nyc-us": DOWN, "ip link show dev wx-nyc-us": DOWN})
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'warp.par-fr.mbp-1')}\t{NOW - 30}\n")
    ctx.runner.dry_run = True
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl") for c in ctx.runner.calls)


def test_a_bad_database_reaches_the_watchdogs_log(make, monkeypatch):
    from wgt import system
    from wgt.errors import WgtError

    def bad(args, env=None, facts=None):
        raise WgtError("devices.db: bad line")
    monkeypatch.setenv("WGT_SKIP_PREFLIGHT", "1")
    monkeypatch.setattr(cli, "load", bad)
    logged = []
    monkeypatch.setattr(system, "journal", lambda runner, tag, msg: logged.append((tag, msg)))
    assert cli.main(["watchdog", "devices"]) == 1
    assert logged and logged[0][0] == "wg-tools-device-watchdog-error" and "devices.db" in logged[0][1]
    # Not under the watchdog's own tag: for WARP's, its last entry is "last WARP port change".
    logged.clear()
    assert cli.main(["watchdog", "warp"]) == 1
    assert logged and logged[0][0] == f"{WARP_WATCHDOG}-error"


def test_wgt_log_shows_the_watchdogs_errors(make, monkeypatch):
    ran = []
    monkeypatch.setattr(os, "execvp", lambda path, cmd: ran.extend(cmd))
    cli.cmd_log(make({}), [])
    for w in WATCHDOGS:
        assert f"SYSLOG_IDENTIFIER={w.name}-error" in ran


def test_a_watchdog_run_doesnt_import_the_http_stack():
    """They run every 10s; urllib is most of what importing them would cost."""
    code = "import sys, wgt.cli, wgt.watchdog; sys.exit('urllib.request' in sys.modules)"
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert subprocess.run([sys.executable, "-c", code], cwd=root).returncode == 0


def test_every_watchdog_has_a_run():
    assert set(watchdog.runs()) == {w.word for w in WATCHDOGS}


def test_a_setup_restart_leaves_a_jumps_warp_down_and_gets_the_watchdogs_patience(make, monkeypatch):
    """exits.sync restarts a changed jump's running tunnels only (one carrying WARP-off
    clients keeps its WARP down), and marks the start as the watchdog does: its next
    run mustn't take a tunnel still handshaking for a silent one."""
    from wgt import exits
    from wgt.system import read_marker
    ctx = make({"ip link show dev px-nyc-us": UP, "ip link show dev wx-nyc-us": DOWN,
                "ip link show dev px-par-fr": DOWN, "ip link show dev wx-par-fr": DOWN,
                "wg show px-nyc-us latest-handshakes": (0, "K\t0\n")})
    monkeypatch.setattr(exits, "write_confs", lambda ctx, e: [e.px, e.wx])
    port = Path(ctx.paths.exit_port_marker("nyc-us"))
    port.write_text("")
    exits.sync(ctx)
    restarts = [c for c in ctx.runner.calls if c.startswith("systemctl restart")]
    assert restarts == ["systemctl restart wg-quick@px-nyc-us"]
    assert read_marker(ctx.paths.exit_marker("nyc-us")) == NOW and not port.exists()
    ctx.runner.calls.clear()
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{pub(ctx, 'nyc-us.phone')}\t{NOW - 30}\n")
    watchdog.run_exits(ctx)
    assert not any(c.startswith("systemctl restart") for c in ctx.runner.calls)


def test_handshakes_are_kept_across_wg0_reloading_a_peer(make):
    """wg0 forgets a peer's handshake when it reloads it (restart, disable/enable):
    the device watchdog keeps the newest, and client list shows that."""
    from wgt import clients, store
    ctx = make({})
    a, b = ctx.snap.clients[0], ctx.snap.clients[1]
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{a.pub}\t{NOW - 300}\n{b.pub}\t0\n")
    watchdog.save_handshakes(ctx)
    assert store.parse_handshakes(Path(ctx.paths.handshake_db).read_text()) == {a.pub: NOW - 300}
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{a.pub}\t0\n")   # reloaded
    rows = {r.name: r.seen for r in clients.client_rows(ctx)}
    assert rows[a.name] == "5m ago" and rows[b.name] in ("never", "disabled")
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, f"{a.pub}\t{NOW - 10}\n")
    watchdog.save_handshakes(ctx)
    assert store.parse_handshakes(Path(ctx.paths.handshake_db).read_text()) == {a.pub: NOW - 10}


def test_saved_handshakes_drop_removed_clients(make):
    from wgt import store
    ctx = make({})
    Path(ctx.paths.handshake_db).write_text(f"gone-key= {NOW - 99}\n")
    ctx.runner.answers["wg show wg0 latest-handshakes"] = (0, "")
    watchdog.save_handshakes(ctx)
    assert store.parse_handshakes(Path(ctx.paths.handshake_db).read_text()) == {}
