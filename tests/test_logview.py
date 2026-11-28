"""The log viewer: history --follow (tail -F of the history file) and --step for
history and log (walk back through it, entry by entry)."""

import os
import re
import threading
import time
from io import StringIO
from pathlib import Path

import pytest

from wgt import cli, logview
from wgt.errors import WgtError

LINES = [f"2026-11-25T00:00:{i:02d}Z wg-tools: wgt: change {i}" for i in range(10)]


def test_keys_walk_back_and_forward():
    assert logview.KEYS[b"k"] == logview.KEYS[b"\r"] == logview.KEYS[b"\x1b[A"] == "older"
    assert logview.KEYS[b"j"] == logview.KEYS[b"\x1b[B"] == "newer"
    assert logview.KEYS[b"q"] == logview.KEYS[b"\x1b"] == "quit"


def test_move_stays_inside():
    assert logview.move("older", 9, 10, 5) == 8
    assert logview.move("older", 0, 10, 5) == 0
    assert logview.move("newer", 9, 10, 5) == 9
    assert logview.move("page_older", 3, 10, 5) == 0
    assert logview.move("oldest", 7, 10, 5) == 0
    assert logview.move("newest", 2, 10, 5) == 9
    assert logview.move("", 4, 10, 5) == 4


def test_window_keeps_older_entries_in_view():
    assert logview.window(5, 4, 10) == 0           # all fit
    assert logview.window(100, 99, 10) == 90       # at the newest: the last screenful
    start = logview.window(100, 50, 9)
    assert start <= 50 < start + 9 and 50 - start > 9 // 2   # more older ones above it than newer below
    assert logview.window(100, 0, 10) == 0


def test_search_both_ways_case_ignored():
    assert logview.search(LINES, 9, "CHANGE 3", older=True) == 3
    assert logview.search(LINES, 3, "change 7", older=False) == 7
    assert logview.search(LINES, 3, "change 7", older=True) is None
    assert logview.search(LINES, 9, "change 9", older=True) is None   # not the current one


def test_screen_marks_the_current_entry_and_shows_it_whole():
    long = LINES[:9] + ["x " * 80]
    text = logview.screen(long, 9, "wgt history", 60, 20)
    rows = text.split("\r\n")
    assert sum("\x1b[7m" in r for r in rows) == 1
    assert "wgt history: 10 of 10" in text
    assert len([r for r in rows if r.startswith(("x x", "  x"))]) >= 2   # wrapped in full
    assert all(len(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", r)) < 60 for r in rows)


def test_follow_prints_new_lines_and_reads_a_rotated_file_from_its_start(tmp_path):
    p = tmp_path / "h.log"
    p.write_text("old\n")
    out = StringIO()
    done = threading.Event()
    t = threading.Thread(target=logview.follow, args=(str(p), out, 0.02, done.is_set))
    t.start()
    try:
        time.sleep(0.1)
        with open(p, "a") as f:
            f.write("new 1\nnew ")
        time.sleep(0.1)
        with open(p, "a") as f:
            f.write("2\n")
        time.sleep(0.1)
        os.rename(p, str(p) + ".1")    # logrotate's move, then a fresh file
        p.write_text("after\n")
        time.sleep(0.15)
    finally:
        done.set()
        t.join(2)
    assert out.getvalue() == "new 1\nnew 2\nafter\n"


def test_history_follow_and_step_from_the_command(make_ctx, monkeypatch, capsys):
    ctx = make_ctx()
    Path(ctx.paths.history_file).write_text("".join(x + "\n" for x in LINES))
    followed, stepped = [], []
    monkeypatch.setattr(logview, "follow", lambda path: followed.append(path))
    monkeypatch.setattr(logview, "step", lambda lines, title: stepped.append((lines, title)))
    monkeypatch.setattr(logview, "can_step", lambda: True)
    ctx.args.follow = True
    cli.cmd_history(ctx, ["2"])
    assert capsys.readouterr().out.splitlines() == LINES[-2:] and followed == [ctx.paths.history_file]
    ctx.args.follow, ctx.args.step = False, True
    cli.cmd_history(ctx, [])
    assert stepped == [(LINES, "wgt history")]   # --step: all of it
    cli.cmd_history(ctx, ["3"])
    assert stepped[-1][0] == LINES[-3:]
    ctx.args.follow = True
    with pytest.raises(WgtError, match="not both"):
        cli.cmd_history(ctx, [])


def test_step_needs_a_terminal(make_ctx, monkeypatch):
    ctx = make_ctx()
    ctx.args.step = True
    monkeypatch.setattr(logview, "can_step", lambda: False)
    with pytest.raises(WgtError, match="terminal"):
        cli.cmd_history(ctx, [])
    with pytest.raises(WgtError, match="terminal"):
        cli.cmd_log(ctx, [])


def test_log_step_reads_the_journal_without_following(make_ctx, monkeypatch):
    ctx = make_ctx()
    ctx.args.step = True
    asked, stepped = [], []
    monkeypatch.setattr(logview, "can_step", lambda: True)
    monkeypatch.setattr(logview, "step", lambda lines, title: stepped.append(lines))
    monkeypatch.setattr(ctx.runner, "query", lambda cmd: asked.append(cmd) or "-- Boot x --\na\nb\n")
    cli.cmd_log(ctx, [])
    assert "-f" not in asked[0] and asked[0][asked[0].index("-n") + 1] == "1000"
    assert stepped == [["a", "b"]]


def test_wgt_ctl_all_refuses_step_and_follow(monkeypatch):
    from wgt import ctl
    from wgt.ctl import remote
    monkeypatch.setattr(remote, "listed", lambda: None)
    for args in (["--step"], ["-f"], ["--follow"]):
        with pytest.raises(WgtError, match="one server"):
            ctl._on_all("history", args)
    with pytest.raises(WgtError, match="one server"):
        ctl._on_all("log", ["--step"])


def test_client_list_watch_redraws_the_table(make_ctx, monkeypatch):
    from wgt import clients
    ctx = make_ctx()
    ctx.args.watch = True
    drawn = []
    monkeypatch.setattr(logview, "can_step", lambda: True)
    monkeypatch.setattr(logview, "watch", lambda draw, title: drawn.extend([draw(), draw(), title]))
    clients.cmd_list(ctx, [])
    first, second, title = drawn
    assert first == second and first.startswith("DEVICE") and "LAST HANDSHAKE" in first
    assert all(c.name in first for c in ctx.snap.clients) and "client list on" in title
    monkeypatch.setattr(logview, "can_step", lambda: False)
    with pytest.raises(WgtError, match="terminal"):
        clients.cmd_list(ctx, [])


def test_alerts_ring_when_a_config_comes_on():
    a = logview.Alerts()
    assert a.update({"iphone"}, "10:00") == []             # the first look only learns
    assert a.update({"iphone"}, "10:01") == []
    assert a.update({"iphone", "laptop"}, "10:02") == ["laptop"]
    assert a.update({"laptop"}, "10:03") == []            # going idle shows, without the bell
    assert a.lines == ["10:03 iphone went idle", "10:02 laptop connected"]


def test_client_list_alert_marks_and_rings(make_ctx, monkeypatch):
    from wgt import clients
    ctx = make_ctx()
    ctx.args.alert = True
    c = ctx.snap.clients[0]
    drawn, hs = [], {}

    def two_looks(draw, title):
        drawn.append(draw())
        hs[c.pub] = int(time.time()) - 5    # it connects
        drawn.append(draw())
    monkeypatch.setattr(logview, "can_step", lambda: True)
    monkeypatch.setattr(logview, "watch", two_looks)
    monkeypatch.setattr(clients.live, "last_handshakes", lambda r, ifc, path: dict(hs))
    clients.cmd_list(ctx, [])
    assert not drawn[0].endswith("\a") and drawn[1].endswith("\a") and f"{c.name} connected" in drawn[1]
    assert "\x1b]9;" not in drawn[0] and f"\x1b]9;{c.name} connected (" in drawn[1]


def test_notices_are_taken_out_of_a_stream_even_split():
    n = logview.notice("puck1.iphone connected (bossk)").encode()
    assert logview.split_notices(b"table" + n + b"\a") == (b"table\a", ["puck1.iphone connected (bossk)"], b"")
    head, tail = n[:6], n[6:]
    out, texts, rest = logview.split_notices(b"abc" + head)
    assert (out, texts, rest) == (b"abc", [], head)
    assert logview.split_notices(rest + tail + b"x") == (b"x", ["puck1.iphone connected (bossk)"], b"")
    assert logview.split_notices(b"\x1b[2Jplain") == (b"\x1b[2Jplain", [], b"")   # other escapes pass


def test_notify_command_by_platform(monkeypatch):
    from wgt.ctl import notify
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(notify.shutil, "which", lambda c: "/usr/bin/" + c)
    cmd = notify.command("wgt", "x connected")
    assert cmd[0] == "osascript" and cmd[-2:] == ["wgt", "x connected"] and "Glass" in cmd[2]
    monkeypatch.setattr(notify.sys, "platform", "linux")
    assert notify.command("wgt", "x") == ["notify-send", "wgt", "x"]
    monkeypatch.setattr(notify.shutil, "which", lambda c: None)
    assert notify.command("wgt", "x") is None


def test_pump_shows_notices_and_passes_the_rest(tmp_path, monkeypatch):
    from wgt.ctl import notify
    r, w = os.pipe()
    os.write(w, b"row 1\n" + logview.notice("a connected").encode() + b"row 2\n")
    os.close(w)
    out_r, out_w = os.pipe()
    shown = []
    with open(out_w, "w") as fake_stdout:
        monkeypatch.setattr(notify.sys, "stdout", fake_stdout)
        notify.pump(r, shown.append)
    assert os.read(out_r, 4096) == b"row 1\nrow 2\n" and shown == ["a connected"]


def test_follow_reads_the_old_files_last_lines_across_a_rotation(tmp_path):
    import io
    import threading

    from wgt import logview
    p = tmp_path / "h.log"
    p.write_text("old\n")
    out, steps = io.StringIO(), []

    def stop():
        steps.append(1)
        if len(steps) == 2:
            with open(p, "a") as f:
                f.write("late line\nhalf")          # appended just before logrotate's rename
            p.rename(tmp_path / "h.log.1")
            p.write_text("new\n")
        return len(steps) > 4

    t = threading.Thread(target=logview.follow, args=(str(p), out, 0.01, stop))
    t.start()
    t.join(5)
    assert out.getvalue() == "late line\nhalf\nnew\n"
