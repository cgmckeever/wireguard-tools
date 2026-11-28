"""tpk-ctl's and wrt-ctl's settings files (wgt/tpk/core.py read_settings, save_setting):
NAME="value" lines read as the shell would, and anything it would read differently refused."""

from __future__ import annotations

import pytest

from wgt.tpk.core import Stop, read_settings, save_setting


def read(tmp_path, text, monkeypatch=None):
    p = tmp_path / "x.conf"
    p.write_text(text)
    return read_settings(str(p))


def test_values(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/h")
    got = read(tmp_path, '# a comment\n\nA="a b"   # why\nB=\'$HOME c\'\nC=word\nD=""\nE="$HOME/x"\nF="${HOME}/y"\n')
    assert got == {"A": "a b", "B": "$HOME c", "C": "word", "D": "", "E": "/h/x", "F": "/h/y"}


@pytest.mark.parametrize("line", [
    'A=x#y',                # the shell reads x#y: not a comment
    'A="a"#c',              # the shell reads a#c
    'A=~/tok',              # the shell expanded ~
    'A="$(date)"',          # only $HOME expands
    'A=b c',
    'export A=1',
])
def test_refused(tmp_path, line):
    with pytest.raises(Stop):
        read(tmp_path, line + "\n")


def test_twice(tmp_path):
    with pytest.raises(Stop):
        read(tmp_path, 'A="1"\nA="2"\n')


def test_not_utf8(tmp_path):
    p = tmp_path / "x.conf"
    p.write_bytes(b'A="\xff"\n')
    with pytest.raises(Stop):
        read_settings(str(p))


def test_save(tmp_path):
    p = tmp_path / "x.conf"
    p.write_text('# head\nA="1"\nB="2"\n')
    save_setting(str(p), "A", "9")
    save_setting(str(p), "C", "3")
    assert p.read_text() == '# head\nA="9"\nB="2"\nC="3"\n'
    assert read_settings(str(p)) == {"A": "9", "B": "2", "C": "3"}
