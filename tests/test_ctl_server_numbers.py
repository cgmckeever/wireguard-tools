"""wgt-ctl's server numbers (fleet/server-list.json): counted up from 1, never given
twice, one server at a time; a server numbered with wgt alone adopted when free, and
what doesn't line up reported, never fixed behind the owner's back (R5, R6)."""

from __future__ import annotations

import os

import pytest

from wgt.const import OLD_NUMBER
from wgt.ctl import fleet_cmds, home, newserver, remote, servernums
from wgt.ctl.servernums import Entry
from wgt.errors import WgtError

# --- wgt-ctl: fleet/server-list.json (R5, R6) ---

def test_wgt_ctl_counts_up_from_1_and_never_gives_a_number_twice():
    assert servernums.next_number({}) == 1
    assert servernums.next_number({"a": Entry(1), "b": Entry(2)}) == 3
    assert servernums.next_number({"a": Entry(4, was=[1]), "gone": Entry(2, removed="2026-01-01")}) == 3
    entries = servernums.given({"a": Entry(1)}, "a", 5)
    assert entries["a"] == Entry(5, was=[1]) and servernums.holder(entries, 1) == "a"
    assert servernums.next_number(entries) == 2


def test_an_adopted_solo_254_doesnt_end_the_count():
    """wgt alone counts down from 254, wgt-ctl up from 1: the two mix. The next is the
    lowest never held (a freed one, in was, stays taken), never one above the highest."""
    entries, _ = servernums.reconcile({"a": Entry(1), "b": Entry(2)}, {"a": "1", "b": "2", "solo": "254"})
    assert entries["solo"] == Entry(254) and servernums.next_number(entries) == 3
    entries = servernums.given(entries, "c", 3)
    assert servernums.next_number(entries) == 4
    entries = servernums.given(entries, "b", 9)            # b's 2 stays taken
    assert servernums.next_number(entries) == 4
    entries = servernums.given(entries, "d", 4)
    assert servernums.next_number({**entries, "e": Entry(5, was=[6, 7])}) == 8


def test_wgt_ctl_refuses_a_255th_server():
    full = {f"s{n}": Entry(n) for n in range(1, 255)}
    with pytest.raises(WgtError, match="no server numbers left"):
        servernums.next_number(full)


def test_the_fleet_file_round_trips_and_refuses_nonsense():
    entries = {"bossk": Entry(1), "dengar": Entry(4, was=[2]), "lando": Entry(3, removed="2026-12-01")}
    assert servernums.parse(servernums.format_entries(entries)) == entries
    for bad in ('{"x": {"number": 0}}', '{"x": {"number": 255}}', '{"x": {"number": 2, "was": ["1"]}}',
                '{"x": {"nr": 2}}', "[]", "nope"):
        with pytest.raises(WgtError, match="server-list.json"):
            servernums.parse(bad)


def test_a_solo_number_is_adopted_when_free():
    entries, notes = servernums.reconcile({"bossk": Entry(1)}, {"bossk": "1", "lando": "254"})
    assert entries["lando"] == Entry(254) and any("lando: its own number 254 adopted" in n for n in notes)


def test_a_solo_number_already_taken_is_reported_not_renumbered():
    before = {"bossk": Entry(1), "gone": Entry(3, removed="2026-01-01")}
    for taken in ("1", "3"):
        entries, notes = servernums.reconcile(before, {"lando": taken})
        assert "lando" not in entries
        assert any(f"lando is number {taken}, which the fleet has for" in n for n in notes)


def test_a_mismatch_is_reported_and_nothing_changes():
    entries, notes = servernums.reconcile({"bossk": Entry(1)}, {"bossk": "7"})
    assert entries == {"bossk": Entry(1)}
    assert notes == ["bossk is number 7, but 1 in the fleet (wgt-ctl bossk number 1 gives it the fleet's; "
                     "wgt-ctl bossk number 7 keeps its own, if free)"]


def test_an_old_server_is_never_adopted_nor_a_clash():
    """Its implied 8 isn't a number: four old servers are four servers with none."""
    seen = dict.fromkeys(("dengar", "ig88", "boba", "bossk"), OLD_NUMBER)
    entries, notes = servernums.reconcile({}, seen)
    assert entries == {} and len(notes) == 4
    assert all("has no number: on 8 until it gets one" in n and "clash" not in n for n in notes)


def test_an_unnumbered_server_is_told_how():
    assert servernums.reconcile({}, {"x": "none"})[1] == ["x has no number: no static addresses (wgt-ctl x number)"]
    assert "but 2 in the fleet" in servernums.reconcile({"x": Entry(2)}, {"x": "none"})[1][0]


@pytest.fixture
def store_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    (tmp_path / "wg-tunnels" / "fleet").mkdir(parents=True)
    return tmp_path


def _faked(monkeypatch, word, rc=0):
    """A server answering `wgt number --tsv` with <word>; the wgt commands run, recorded."""
    ran = []
    monkeypatch.setattr(remote, "ssh", lambda target, command, **k: (0, word + "\n"))
    monkeypatch.setattr(remote, "do_wgt", lambda s, args: ran.append(args) or rc)
    monkeypatch.setattr(fleet_cmds.tunnels, "deliver", lambda s: 0)
    return ran


BOSSK = remote.Server("bossk", "root@bossk")


def test_wgt_ctl_number_gives_the_next_free_one(store_home, monkeypatch):
    fleet_cmds.write_servers({"dengar": Entry(1), "gone": Entry(2, removed="2026-01-01")})
    ran = _faked(monkeypatch, OLD_NUMBER)
    assert fleet_cmds.do_number(BOSSK, []) == 0
    assert ran == [["number", "3"]] and fleet_cmds.read_servers()["bossk"] == Entry(3)


def test_wgt_ctl_number_records_nothing_when_wgt_fails(store_home, monkeypatch):
    ran = _faked(monkeypatch, "none", rc=1)
    assert fleet_cmds.do_number(BOSSK, ["--yes"]) == 1
    assert ran == [["number", "1", "--yes"]] and "bossk" not in fleet_cmds.read_servers()


def test_wgt_ctl_number_never_gives_a_taken_one(store_home, monkeypatch):
    fleet_cmds.write_servers({"dengar": Entry(4, was=[2])})
    _faked(monkeypatch, "none")
    for taken in ("4", "2"):
        with pytest.raises(WgtError, match=f"number {taken} is dengar's"):
            fleet_cmds.do_number(BOSSK, [taken])


def test_wgt_ctl_number_adopts_its_own_when_free(store_home, monkeypatch):
    ran = _faked(monkeypatch, "200")
    assert fleet_cmds.do_number(BOSSK, []) == 0
    assert ran == [] and fleet_cmds.read_servers()["bossk"] == Entry(200)


def test_wgt_ctl_number_changes_one_keeping_the_old_taken(store_home, monkeypatch):
    fleet_cmds.write_servers({"bossk": Entry(1)})
    ran = _faked(monkeypatch, "1")
    assert fleet_cmds.do_number(BOSSK, ["5"]) == 0
    assert ran == [["number", "5"]] and fleet_cmds.read_servers()["bossk"] == Entry(5, was=[1])


def test_wgt_ctl_number_dry_run_records_nothing(store_home, monkeypatch):
    ran = _faked(monkeypatch, "none")
    fleet_cmds.do_number(BOSSK, ["--dry-run"])
    assert ran == [["number", "1", "--dry-run"]] and not os.path.exists(home.servers_file())


def test_wgt_ctl_never_numbers_several_servers_at_once():
    from wgt import ctl
    with pytest.raises(WgtError, match="takes one server, not all"):
        ctl._on_all("number", [])


def test_init_gives_a_new_server_the_next_number(store_home):
    fleet_cmds.write_servers({"dengar": Entry(1)})
    assert newserver._with_number("lando", ["--port", "1"], "none") == (["--port", "1", "--server-number", "2"], 2)
    assert newserver._with_number("lando", ["--server-number", "9"], "none") == (["--server-number", "9"], 9)
    with pytest.raises(WgtError, match="dengar's"):
        newserver._with_number("lando", ["--server-number", "1"], "none")


def test_remove_keeps_the_number_taken(store_home):
    fleet_cmds.write_servers({"lando": Entry(2)})
    fleet_cmds.forget_server_number("lando")
    entries = fleet_cmds.read_servers()
    assert entries["lando"].removed and servernums.holder(entries, 2) == "lando"
    assert servernums.next_number(entries) == 1 and servernums.next_number({**entries, "x": Entry(1)}) == 3
