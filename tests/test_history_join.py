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


def test_a_command_with_a_newline_writes_one_line():
    line = system.history_line("wg-tools", "jump added", "wgt jump add x - --label Paris\n2026-01-01T00:00:00Z forged")
    assert line.count("\n") == 1 and "forged" in line
