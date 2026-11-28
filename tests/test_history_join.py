"""The history across a restore (backup.join_history) and its lines (system.history_line)."""

from __future__ import annotations

import pytest

from wgt import system
from wgt.backup import join_history


def lines(*a):
    return b"".join(x.encode() + b"\n" for x in a)


@pytest.mark.parametrize("archived,here,joined", [
    (("1", "2"), ("1", "2", "3"), ("1", "2", "3")),          # in place: the archive's start is here already
    (("1", "2"), ("1", "2"), ("1", "2")),                    # a stopped restore, run again
    (("1", "2"), (), ("1", "2")),
    (("1", "2"), ("3",), ("1", "2", "3")),                    # a new machine
    (("1", "2", "3"), ("2", "3", "4"), ("1", "2", "3", "4")),
])
def test_a_restore_never_repeats_the_history(archived, here, joined):
    assert join_history(lines(*archived), lines(*here)) == lines(*joined)


def test_a_cut_short_archives_last_line_isnt_joined_into_heres():
    # its "x" (no newline) isn't a whole line here: nothing is shared, so nothing dropped
    assert join_history(b"xy\ny\nx", b"y\nxy\ny\n") == b"xy\ny\nx" + b"y\nxy\ny\n"


def test_a_command_with_a_newline_writes_one_line():
    line = system.history_line("wg-tools", "jump added", "wgt jump add x - --label Paris\n2026-01-01T00:00:00Z forged")
    assert line.count("\n") == 1 and "forged" in line


def test_a_cut_short_gz_is_skipped_and_counted_once(tmp_path):
    import gzip
    p = tmp_path / "wireguard-tools.log"
    p.write_text("3\n")
    (tmp_path / "wireguard-tools.log.1").write_text("2\n")
    whole = gzip.compress(b"2\n")
    (tmp_path / "wireguard-tools.log.1.gz").write_bytes(whole[: len(whole) // 2])   # logrotate mid-compress
    (tmp_path / "wireguard-tools.log.2.gz").write_bytes(gzip.compress(b"1\n"))
    (tmp_path / "wireguard-tools.log.3.gz").write_bytes(whole[:10])                  # cut short
    assert system.read_history(str(p)) == ["1", "2", "3"]
