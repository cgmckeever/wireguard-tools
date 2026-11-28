"""The store's appliances (wgt/ctl/home.py): fleet/appliances/<name>/ with a role folder
each (puck/, router/) and one wifi.conf; and the one-time move from fleet/pucks/ and
fleet/openwrt/, merging a box that was in both."""

from __future__ import annotations

import pytest

from wgt.ctl import home


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    return tmp_path / "wg-tunnels"


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_paths_and_roles(store):
    put(store / "fleet" / "appliances" / "gl" / "puck" / "puck.conf", "")
    put(store / "fleet" / "appliances" / "gl" / "router" / "router.conf", "")
    put(store / "fleet" / "appliances" / "pi" / "puck" / "puck.conf", "")
    put(store / "fleet" / "appliances" / "tm" / "router" / "router.conf", "")
    (store / "fleet" / "appliances" / "empty").mkdir()
    assert home.with_role("puck") == ["gl", "pi"]
    assert home.with_role("router") == ["gl", "tm"]
    assert home.appliance_wifi("gl") == str(store / "fleet" / "appliances" / "gl" / "wifi.conf")


def test_move_merges_a_box_in_both(store):
    old = store / "fleet"
    put(old / "pucks" / "pi" / "puck.conf", "P")
    put(old / "pucks" / "pi" / "gateways" / "bossk.conf", "G")
    put(old / "pucks" / "both" / "puck.conf", "P2")
    put(old / "pucks" / "both" / "wifi.conf", "# puck's\nHome::secret12\nCafe::\n")
    put(old / "openwrt" / "both" / "wifi.conf", "# router's\nHome::secret12\nHotel::\n")
    put(old / "openwrt" / "tm" / "router.conf", "R")
    put(old / "openwrt" / "tm" / "wifi.conf", "Home::other123\n")
    put(old / "openwrt" / "tm" / "backups" / "b.tar.gz", "B")
    said = home.migrate_appliances()
    a = store / "fleet" / "appliances"
    assert (a / "pi" / "puck" / "puck.conf").read_text() == "P"
    assert (a / "pi" / "puck" / "gateways" / "bossk.conf").read_text() == "G"
    assert (a / "tm" / "router" / "router.conf").read_text() == "R"
    assert (a / "tm" / "router" / "backups" / "b.tar.gz").read_text() == "B"
    assert (a / "tm" / "wifi.conf").read_text() == "Home::other123\n"
    # both: one list, the puck's first, the router's new network added; no router/ (no router.conf)
    assert (a / "both" / "wifi.conf").read_text() == "# puck's\nHome::secret12\nCafe::\nHotel::\n"
    assert not (a / "both" / "router").exists()
    assert not (old / "pucks").exists() and not (old / "openwrt").exists()
    assert any("added Hotel" in line for line in said)
    assert home.migrate_appliances() == []            # once


def test_move_keeps_a_list_whose_password_differs(store):
    put(store / "fleet" / "pucks" / "x" / "wifi.conf", "Home::first1234\n")
    put(store / "fleet" / "pucks" / "x" / "puck.conf", "")
    put(store / "fleet" / "openwrt" / "x" / "wifi.conf", "Home::second123\n")
    put(store / "fleet" / "openwrt" / "x" / "router.conf", "")
    said = home.migrate_appliances()
    box = store / "fleet" / "appliances" / "x"
    assert (box / "wifi.conf").read_text() == "Home::first1234\n"
    assert (box / "wifi.conf.router-was").read_text() == "Home::second123\n"
    assert any("another password" in line for line in said)


def test_move_never_overwrites(store):
    put(store / "fleet" / "appliances" / "x" / "puck" / "puck.conf", "NEW")
    put(store / "fleet" / "pucks" / "x" / "puck.conf", "OLD")
    said = home.migrate_appliances()
    assert (store / "fleet" / "appliances" / "x" / "puck" / "puck.conf").read_text() == "NEW"
    assert (store / "fleet" / "pucks" / "x" / "puck.conf").read_text() == "OLD"
    assert any("is there already" in line for line in said)
