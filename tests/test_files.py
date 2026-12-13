"""system.Files (writes with backups) and the store's robustness."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest
from conftest import temp_paths

from wgt import store
from wgt.const import Paths
from wgt.errors import WgtError
from wgt.system import FakeRunner, Files, Out, copy_order, is_copy_of


@pytest.fixture
def files(tmp_path):
    def make(dry_run=False):
        paths = temp_paths(tmp_path)
        os.makedirs(paths.wg_dir, exist_ok=True)
        return Files(paths, FakeRunner(dry_run=dry_run, out=Out()), clock=iter(range(1, 10 ** 6)).__next__)
    return make


def test_write_unchanged_changed_and_mode(files):
    f = files()
    p = f.paths.wg("x.conf")
    assert f.write(p, 0o600, "a\n") is True
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert f.write(p, 0o600, "a\n") is False
    assert f.write(p, 0o644, "b\n") is True
    assert store.backup_orig(store.read_text(f.paths.backup_map), p) == "NEW"


def test_put_writes_beside_and_renames_with_no_copy_and_keeps_the_mode(files, monkeypatch):
    """Files.put (wgt gateway's files, not the server's): only when the text differs, through
    a dot file in the target's own folder renamed over it; no change copy or backup record;
    an unchanged file still gets the mode it should have. A dry run writes nothing."""
    f = files()
    p = f.paths.wg("sub", "link.conf")
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append((a, b)), real(a, b)))
    assert f.put(p, 0o600, "a\n") is True
    assert len(seen) == 1 and seen[0][1] == p and os.path.dirname(seen[0][0]) == os.path.dirname(p)
    assert os.path.basename(seen[0][0]).startswith(".")
    os.chmod(p, 0o644)
    assert f.put(p, 0o600, "a\n") is False and len(seen) == 1
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert f.put(p, 0o755, "b\n") is True and oct(os.stat(p).st_mode & 0o777) == "0o755"
    assert not os.path.exists(f.paths.backup_map) and not os.path.exists(f.change_dir(p))
    assert sorted(os.listdir(os.path.dirname(p))) == ["link.conf"]           # no temp file left
    dry = files(dry_run=True)
    assert dry.put(p, 0o600, "c\n") is True and Path(p).read_text() == "b\n"


def test_hand_made_bak_survives(files):
    f = files()
    p = f.paths.wg("wg0.conf")
    Path(p).write_text("old\n")
    Path(p + ".bak").write_text("mine\n")
    f.write(p, 0o600, "new\n")
    f.write(p, 0o600, "newer\n")
    assert Path(p + ".bak").read_text() == "mine\n"
    assert not is_copy_of("wg0.conf.bak", "wg0.conf") and is_copy_of("wg0.conf.20260101-000000.bak", "wg0.conf")


def test_prune_keeps_original_and_five_newest(files):
    f = files()
    p = f.paths.wg("c.conf")
    Path(p).write_text("0\n")
    for i in range(1, 10):
        f.write(p, 0o600, f"{i}\n")
    d = f.change_dir(p)
    copies = sorted(n for n in os.listdir(d) if is_copy_of(n, "c.conf"))
    orig = store.backup_orig(store.read_text(f.paths.backup_map), p)
    assert os.path.basename(orig) in copies and len(copies) == 6
    assert Path(orig).read_text() == "0\n"


def test_prune_keeps_a_second_copy_within_the_same_second(files):
    """<stamp>.<n>.bak counts up within a second, and sorts by number (.10 after .9)."""
    f = files()
    f.clock = lambda: 0
    p = f.paths.wg("c.conf")
    Path(p).write_text("0\n")
    for i in range(1, 14):
        f.write(p, 0o600, f"{i}\n")
    d = f.change_dir(p)
    kept = {Path(os.path.join(d, n)).read_text() for n in os.listdir(d) if is_copy_of(n, "c.conf")}
    assert kept == {"0\n", "8\n", "9\n", "10\n", "11\n", "12\n"}   # the original and the five newest


def test_same_second_copies_after_prune_took_the_plain_bak(files):
    """A file wgt made (original NEW): prune removes the second's plain .bak, and the
    next copy that second must still count up, not take .bak and sort as the oldest."""
    f = files()
    f.clock = lambda: 0
    p = f.paths.wg("c.conf")
    for i in range(12):
        f.write(p, 0o600, f"{i}\n")
    d = f.change_dir(p)
    kept = {Path(os.path.join(d, n)).read_text() for n in os.listdir(d) if is_copy_of(n, "c.conf")}
    assert kept == {"6\n", "7\n", "8\n", "9\n", "10\n"}   # the five newest


def test_copy_order_reads_old_pid_names_too():
    names = ["c.conf.20260101-000000.4321.bak", "c.conf.20260101-000000.bak", "c.conf.20251231-235959.bak"]
    assert sorted(names, key=lambda n: copy_order(n, "c.conf")) == [names[2], names[1], names[0]]


def test_copy_order_reads_an_old_pid_chain_as_newer():
    # an older wgt's third copy within a second was .<pid>.<pid>.bak
    names = ["c.conf.20260101-000000.4321.4321.bak", "c.conf.20260101-000000.4321.bak",
             "c.conf.20260101-000000.bak"]
    assert sorted(names, key=lambda n: (copy_order(n, "c.conf"), n)) == [names[2], names[1], names[0]]


def test_dry_run_hides_secret_files(files, capsys):
    f = files(dry_run=True)
    psk = os.path.join(f.paths.psk_dir, "phone.psk")
    f.write(psk, 0o600, "SECRETPSKVALUE=\n")
    f.write(f.paths.wg("c.conf"), 0o600, "PrivateKey = SECRETPRIV=\nAddress = 1\n")
    printed = capsys.readouterr().out
    assert "SECRETPSKVALUE" not in printed and "SECRETPRIV" not in printed
    assert not os.path.exists(psk)


def test_forget_removes_copies_and_record(files):
    f = files()
    p = f.paths.wg("gone.conf")
    f.write(p, 0o600, "1\n")
    f.write(p, 0o600, "2\n")
    f.forget(p)
    assert not os.path.exists(p)
    assert not [n for n in os.listdir(f.change_dir(p)) if is_copy_of(n, "gone.conf")]
    assert store.backup_orig(store.read_text(f.paths.backup_map), p) == ""


@pytest.mark.parametrize("line", ["par-fr", "par-fr x Paris", "par-fr 0 Paris", "par-fr 24 Paris", "x 1 bad"])
def test_bad_exits_db_lines_refused(line):
    with pytest.raises(WgtError, match="exits.db"):
        store.parse_exits(line + "\n")


@pytest.mark.parametrize("line", ["par-fr 1", "par-fr 1 Pro,ton Paris", "par-fr 1 Proton"])
def test_bad_exits_db_lines_refused_in_todays_format(line):
    with pytest.raises(WgtError, match="code index provider place"):
        store.parse_exits(f"{store.EXITS_HEADER}\n{line}\n")


@pytest.mark.parametrize("line", ["phone", "phone notanip KEY", "phone 10.0.0.2"])
def test_bad_clients_db_lines_refused(line):
    with pytest.raises(WgtError, match="clients.db"):
        store.parse_clients(line + "\n")


def test_db_tolerates_tabs_and_crlf():
    c = store.parse_clients("a\t10.0.0.2\tK\t0.0.0.0/0\r\n")[0]
    assert (c.name, c.ip, c.pub, c.allowed) == ("a", "10.0.0.2", "K", "0.0.0.0/0")


def test_read_text_keeps_bytes(tmp_path):
    p = tmp_path / "x"
    p.write_bytes(b"caf\xe9\r\n")
    assert store.read_text(str(p)).endswith("\r\n")


def test_temp_paths_moves_every_path(tmp_path):
    """A field added to Paths must not leave a test pointed at the real system."""
    moved = temp_paths(tmp_path)
    for f in dataclasses.fields(Paths):
        assert getattr(moved, f.name).startswith(str(tmp_path)), f.name
        assert getattr(moved, f.name) != f.default, f.name
