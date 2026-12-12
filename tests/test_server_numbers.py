"""A device network per server: each server's number S makes its devices 10.9.S.n and
itself 10.9.S.1. Numbering with wgt alone, a server with no number, one set up before
numbers (on 8 until it gets one), the configs to re-send after a switch, and backups.
wgt-ctl's side is in test_ctl_server_numbers.py; the switch itself (every rule, killed
at every step) in test_invariants.py; the rendered rules in the exits fixture's goldens
(server 3)."""

from __future__ import annotations

import os
import tarfile
import time
from pathlib import Path

import pytest
from conftest import KEYS  # noqa: F401  (make_ctx's answers)

from wgt import backup, checks, clients, config, devices, ops, render, rules, server, store, ui
from wgt.config import number_hint, number_of, server_number_word
from wgt.const import OLD_NUMBER
from wgt.errors import WgtError

# --- the number words a server keeps ---


@pytest.mark.parametrize("state,word,n", [
    ("", "none", None),                                     # never set up
    ("WG_SUBNET=10.2.10.0/24\n", OLD_NUMBER, 8),            # set up before numbers: on 8 (R7)
    ("WG_SUBNET=10.2.10.0/24\nSERVER_NUMBER=none\n", "none", None),
    ("SERVER_NUMBER=1\n", "1", 1), ("SERVER_NUMBER=254\n", "254", 254),
])
def test_a_servers_number_as_its_state_file_says(state, word, n):
    assert server_number_word(state) == word and number_of(word) == n


@pytest.mark.parametrize("bad", ["0", "255", "08x", "-1"])
def test_a_number_outside_1_254_is_refused(bad):
    assert not config.valid_server_number(bad)
    with pytest.raises(WgtError, match="isn't a server number"):
        server_number_word(f"SERVER_NUMBER={bad}\n")


def test_the_device_network_follows_the_number(make_ctx):
    cfg = make_ctx().cfg     # the exits fixture is server 3
    assert (cfg.device_net, cfg.device_server_ip, cfg.device_ip(4)) == ("10.9.3.0/24", "10.9.3.1", "10.9.3.4")
    cfg.number_word = "none"
    assert (cfg.device_net, cfg.device_server_ip, cfg.device_ip(4)) == ("", "", "")


def test_a_server_set_up_before_numbers_runs_on_8(make_ctx):
    """R7: the update changes nothing there (its goldens, basic/direct/routes, are unchanged too)."""
    ctx = make_ctx("basic")
    assert ctx.cfg.number_word == OLD_NUMBER and ctx.cfg.device_net == "10.9.8.0/24"
    server.save_config(ctx)     # its next setup writes it down: its backups are then told from older ones
    assert store.state_get(ctx.snap.state, "SERVER_NUMBER") == OLD_NUMBER


# --- numbering with wgt alone (R5) ---

def _fresh(ctx, tty=True, monkeypatch=None):
    """<ctx> as on a server never set up: no subnet saved, no number."""
    ops.state_unset(ctx, "WG_SUBNET", "SERVER_NUMBER")
    ctx.cfg.saved.pop("WG_SUBNET", None)
    ctx.cfg.number_word = server_number_word(ctx.snap.state)
    ctx.args.yes = not tty
    return ctx


def test_a_first_setup_asks_suggesting_254(make_ctx, monkeypatch):
    ctx = _fresh(make_ctx())
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    asked = []
    monkeypatch.setattr(ui, "ask", lambda prompt, *a: asked.append(prompt) or "")
    server.settle_number(ctx)
    assert ctx.cfg.number_word == "254" and "[254]" in asked[0]


def test_a_first_setup_takes_a_typed_number_and_asks_again_after_a_bad_one(make_ctx, monkeypatch):
    ctx = _fresh(make_ctx())
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    replies = iter(["255", "12"])
    monkeypatch.setattr(ui, "ask", lambda prompt, *a: next(replies))
    server.settle_number(ctx)
    assert ctx.cfg.number_word == "12"


def test_unattended_without_the_option_leaves_it_unnumbered(make_ctx):
    ctx = _fresh(make_ctx(), tty=False)
    server.settle_number(ctx)
    assert ctx.cfg.number_word == "none"
    server.save_config(ctx)
    assert store.state_get(ctx.snap.state, "SERVER_NUMBER") == "none"


def test_unattended_with_the_option(make_ctx):
    ctx = _fresh(make_ctx(argv=["--server-number", "7"]), tty=False)
    server.settle_number(ctx)
    assert ctx.cfg.number_word == "7"


@pytest.mark.parametrize("word", ["0", "255", "x"])
def test_the_option_is_1_to_254(make_ctx, word):
    ctx = _fresh(make_ctx(argv=["--server-number", word]), tty=False)
    with pytest.raises(WgtError, match="1-254"):
        server.settle_number(ctx)


def test_setup_keeps_a_number_and_never_asks_again(make_ctx, monkeypatch):
    ctx = make_ctx()
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda *a: pytest.fail("asked again"))
    ctx.args.yes = False
    server.settle_number(ctx)
    assert ctx.cfg.number_word == "3"


def test_setup_never_changes_a_number_it_has(make_ctx):
    with pytest.raises(WgtError, match="wgt number 5"):
        server.settle_number(make_ctx(argv=["--server-number", "5"]))


def test_setup_gives_an_old_server_its_first_number(make_ctx):
    ctx = make_ctx("basic", argv=["--server-number", "5"])
    server.settle_number(ctx)
    assert ctx.cfg.device_net == "10.9.5.0/24"


def test_wgt_number_shows_it(make_ctx, capsys):
    server.cmd_number(make_ctx(argv=["--tsv"]), [])
    assert capsys.readouterr().out.strip() == "3"
    server.cmd_number(make_ctx(), [])
    assert "3 (devices 10.9.3.0/24, the server 10.9.3.1)" in capsys.readouterr().out


@pytest.mark.parametrize("word", ["0", "255", "lots"])
def test_wgt_number_refuses_a_bad_one(make_ctx, word):
    with pytest.raises(WgtError, match="usage"):
        server.cmd_number(make_ctx(), [word])


def test_wgt_number_runs_setup_with_it(make_ctx, monkeypatch):
    ctx = make_ctx()
    ran = []
    monkeypatch.setattr(server, "cmd_setup", lambda c, words: ran.append((c.args.server_number, c.args.renumber)))
    server.cmd_number(ctx, ["9"])
    assert ran == [("9", True)]
    server.settle_number(ctx)     # what setup then does: the change is allowed
    assert ctx.cfg.number_word == "9"


# --- a server with no number (R7) ---

def _unnumbered(make_ctx):
    ctx = make_ctx()
    ctx.cfg.number_word = "none"
    return ctx


def test_no_number_no_static_addresses(make_ctx):
    ctx = _unnumbered(make_ctx)
    conf = ops.render_wg_conf(ctx)
    address = next(line for line in conf.splitlines() if line.startswith("Address = "))
    assert "10.9." not in address and "10.9." not in conf
    hooks = rules.hook_cmds(ctx.cfg, ctx.snap, "eth0", up=True)
    assert not any("WGT-DEVICES" in h or "WGT-DEVICE-SRC" in h or "unreachable" in h and "9300" in h for h in hooks)
    assert any("WGT-PEERS" in h for h in hooks) and any("WGT-SERVER" in h for h in hooks)   # groups still hold
    assert devices.desired(ctx.snap, {}, 0, None) == ({}, [])


def test_no_number_no_device_network_line(make_ctx):
    ctx = _unnumbered(make_ctx)
    text = render.render_client_conf(ctx.cfg, ctx.snap, "x", "10.2.10.9", "PRIV", "PUB", "PSK", "e", "0.0.0.0/0")
    assert "# device-network:" not in text and "[Interface]" in text


def test_no_number_says_so_and_names_both_ways(make_ctx, capsys):
    ctx = _unnumbered(make_ctx)
    ctx.args.device_number = ""
    devices.ensure_number(ctx, "newdev")
    out = capsys.readouterr().out
    assert "no static address until this server has a number" in out and number_hint("boba") in out
    assert number_hint("boba") == "wgt-ctl boba number, or on the server: wgt number <1-254>"
    assert devices.static_of(ctx, "newdev") == f"number {ctx.snap.device_number('newdev')}"


def test_no_number_wgt_test_warns_and_wg0_holds_no_device_address(make_ctx):
    ctx = _unnumbered(make_ctx)
    ctx.runner.answers["ip -4 -o addr show dev wg0"] = (0, "85: wg0 inet 10.2.10.1/24 scope global wg0\n")
    assert checks.Tests(ctx).device_net_ok()
    ctx.runner.answers["ip -4 -o addr show dev wg0"] = (0, "85: wg0 inet 10.9.8.1/24 scope global wg0\n")
    assert not checks.Tests(ctx).device_net_ok()


def test_the_summary_says_which_network(make_ctx):
    lines = dict(checks.summary_lines(make_ctx()))
    assert lines["number"] == "3: devices 10.9.3.0/24"
    old = dict(checks.summary_lines(make_ctx("basic") if False else _old(make_ctx)))
    assert old["number"].startswith("none, on 8: devices 10.9.8.0/24") and "wgt-ctl boba number" in old["number"]


def _old(make_ctx):
    ctx = make_ctx()
    ctx.cfg.number_word = OLD_NUMBER
    return ctx


# --- configs to re-send after a switch (R9) ---

def _with_files(ctx, net="10.9.8.0/24"):
    """Every config with a file, its header naming <net>."""
    os.makedirs(ctx.paths.client_dir, exist_ok=True)
    for c in ctx.snap.clients:
        with open(clients.client_conf(ctx, c.name), "w") as f:
            f.write(f"# wireguard-tools client: {c.name} on boba\n# exit: x\n# device-network: {net}\n"
                    f"[Interface]\nAddress = {c.ip}/32\n")
    return ctx


def test_the_switch_rewrites_each_header_and_lists_it_to_re_send(make_ctx, capsys):
    ctx = _with_files(make_ctx(), "10.9.8.0/24")     # issued on 8; the server is now 3
    names = [c.name for c in ctx.snap.clients]
    assert checks.Tests(ctx).resend_due() == names    # the header alone already says so
    server.sync_client_configs(ctx, "boba")
    assert sorted(ctx.snap.resend) == sorted(names)
    for c in ctx.snap.clients:
        assert render.device_network_of(store.read_text(clients.client_conf(ctx, c.name))) == "10.9.3.0/24"
    assert "re-send them" in capsys.readouterr().err
    assert checks.Tests(ctx).resend_due() == names    # until handed out
    server.sync_client_configs(ctx, "boba")           # a second setup: nothing new
    assert sorted(ctx.snap.resend) == sorted(names)


def test_a_current_header_isnt_listed(make_ctx):
    ctx = _with_files(make_ctx(), "10.9.3.0/24")
    server.sync_client_configs(ctx, "boba")
    assert ctx.snap.resend == [] and checks.Tests(ctx).resend_due() == []


def test_handed_out_configs_leave_the_list(make_ctx, monkeypatch):
    ctx = _with_files(make_ctx(), "10.9.8.0/24")
    server.sync_client_configs(ctx, "boba")
    first, second, *rest = [c.name for c in ctx.snap.clients]
    monkeypatch.setattr(clients, "show_qr", lambda c, conf: None)
    clients.show(ctx, first, qr=False)               # shown without its QR code: not handed out
    assert first in ctx.snap.resend
    clients.show(ctx, first, qr=True)
    clients.cmd_sent(ctx, [second])                  # wgt-ctl sync copied it
    assert first not in ctx.snap.resend and second not in ctx.snap.resend
    assert sorted(ctx.snap.resend) == sorted(rest)


def test_the_list_follows_a_rename_and_a_remove(make_ctx):
    ctx = _with_files(make_ctx(), "10.9.8.0/24")
    server.sync_client_configs(ctx, "boba")
    with open(ctx.paths.psk("mbp-1"), "w") as f:
        f.write("PSK=\n")
    clients.cmd_rename(ctx, ["mbp-1", "mbp-2"])
    assert "mbp-2" in ctx.snap.resend and "mbp-1" not in ctx.snap.resend
    clients.cmd_remove(ctx, ["mbp-2"])
    assert "mbp-2" not in ctx.snap.resend


def test_wgt_test_warns_about_them(make_ctx, capsys, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)   # its waits for handshakes
    ctx = _with_files(make_ctx(), "10.9.8.0/24")
    server.sync_client_configs(ctx, "boba")
    capsys.readouterr()
    checks.Tests(ctx).run()
    assert "WARN configs to re-send, their device network is now 10.9.3.0/24" in capsys.readouterr().out


# --- backups (R10) ---

def _archive(tmp_path, ctx, state):
    path = tmp_path / "a.tar.gz"
    src = tmp_path / "src-state"
    src.write_text(state)
    with tarfile.open(path, "w:gz") as t:
        t.add(src, arcname=ctx.paths.state.lstrip("/"))
    return str(path)


def _restorable(ctx):
    ops.state_unset(ctx, "WARP", "SETUP_DONE")
    for db in (ctx.paths.client_db, ctx.paths.exit_db, ctx.paths.device_db, ctx.paths.disabled_db):
        if os.path.exists(db):
            os.remove(db)
    ctx.reload()
    return ctx


def test_a_backup_from_before_numbers_is_refused_naming_the_commit(make_ctx, tmp_path, monkeypatch):
    """R10b: restored by the code it was made with, which the refusal names."""
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("restored: ran setup"))   # never the real wgt
    ctx = _restorable(make_ctx(argv=["restore"]))
    archive = _archive(tmp_path, ctx, "SETUP_DONE=1\nWG_SUBNET=10.2.10.0/24\n")
    with pytest.raises(WgtError, match=r"before servers had numbers.*commit 7fa975b"):
        backup.cmd_restore(ctx, [archive])


def test_a_new_backup_restores_onto_its_own_number(make_ctx, tmp_path, monkeypatch):
    """R10a: the number comes back with the rest, so setup runs on 10.9.S.x."""
    ctx = _restorable(make_ctx(argv=["restore"]))
    archive = _archive(tmp_path, ctx, "SETUP_DONE=1\nWG_SUBNET=10.2.10.0/24\nSERVER_NUMBER=6\n")
    monkeypatch.setattr(os, "execv", lambda *a: (_ for _ in ()).throw(SystemExit("setup")))
    with pytest.raises(SystemExit):
        backup.cmd_restore(ctx, [archive])
    state = store.read_text(ctx.paths.state)
    assert store.state_get(state, "SERVER_NUMBER") == "6" and not store.state_get(state, "SETUP_DONE")
    assert server_number_word(state) == "6"


def test_a_backup_says_the_number_even_of_a_server_set_up_before_them(make_ctx, tmp_path, monkeypatch):
    """A backup only reads: an older server's live state is left byte for byte, and the
    number word goes into the archive's copy alone. Restored, that copy reads as old-8."""
    ctx = make_ctx("basic", argv=["backup"])
    live = Path(ctx.paths.state).read_bytes()
    assert not store.state_get(ctx.snap.state, "SERVER_NUMBER")

    def tar(args, check=True, **k):    # tar -czf <archive> -P <sources...>: the state as it is on disk
        with tarfile.open(args[2], "w:gz") as t:
            t.add(ctx.paths.state, arcname=ctx.paths.state)
        return 0, ""
    monkeypatch.setattr(ctx.runner, "run", tar)
    backup.cmd_backup(ctx, [str(tmp_path / "out")])
    assert Path(ctx.paths.state).read_bytes() == live
    archive = next(str(p) for p in (tmp_path / "out").iterdir() if p.name.endswith(".tar.gz"))
    archived = backup._archive_state(archive, ctx.paths)
    assert archived == store.state_set(live.decode(), "SERVER_NUMBER", OLD_NUMBER)
    assert not backup.before_numbers(archived)
    assert server_number_word(archived) == OLD_NUMBER and number_of(OLD_NUMBER) == 8
    assert backup.check_archive(archive, ctx.paths) == [ctx.paths.state]
