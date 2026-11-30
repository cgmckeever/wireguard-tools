"""wgt/wrt/rules.py: the uci batch a router's sync gets (review 1795999646 M1). The script
itself is pinned (tests/golden/router/batch.txt), its numbers are router.sh's, and it applies
on any box, as uci batch takes it, without a line failing: fresh, already synced, an older
wrt's. What the box ends up with is tests/test_router_golden.py's."""

from __future__ import annotations

import pytest
from conftest import assert_golden
from openwrt.harness import OPENWRT, Box
from test_openwrt_shell import fresh_router

from wgt.wrt.rules import router_constant, rules_batch

BATCH = rules_batch(str(OPENWRT))


def test_the_batch_is_what_the_golden_says():
    assert_golden("router", "batch.txt", BATCH)


def test_its_table_and_mark_are_router_shs():
    text = (OPENWRT / "router.sh").read_text()
    assert "\nTABLE=2600 " in text and "\nMARK=0x2600 " in text
    assert (router_constant(str(OPENWRT), "TABLE"), router_constant(str(OPENWRT), "MARK")) == ("2600", "0x2600")
    assert "lookup='2600'" in BATCH and "mark='0x2600'" in BATCH and "priority='2599'" in BATCH
    with pytest.raises(ValueError):
        router_constant(str(OPENWRT), "NO_SUCH")


def test_no_line_puts_a_key_or_a_setting_of_the_routers_own():
    """Only wrt's sections (wr_*), and nothing of the kill switch's state: that's the box's."""
    for line in BATCH.splitlines():
        ref = line.split()[1]
        assert ref.split(".")[1].startswith("wr_"), line
    assert "enabled" not in BATCH


def applied(b: Box, times: int = 1) -> str:
    for _ in range(times):
        rc, _, err = b._run(["uci", "batch"], stdin=BATCH)
        assert rc == 0, err                       # the fake stops at a failed line: none may fail
    return b.show("network") + b.show("firewall")


def test_it_applies_on_a_fresh_box_and_again_the_same(tmp_path):
    b = fresh_router(tmp_path)
    once = applied(b)
    assert applied(b) == once
    rules = [x.split("=")[0] for x in b.show("firewall").splitlines() if x.endswith("=rule")]
    assert rules[:2] == ["firewall.wr_tun_ok", "firewall.wr_block"]


def test_it_applies_over_an_older_wrts_and_leaves_wrts_rules_whole(tmp_path):
    b = fresh_router(tmp_path)
    b.uci("set firewall.wr_block_up=rule", "set firewall.wr_block=rule", "set firewall.wr_block.dest=wan",
          "set firewall.wr_block.extra=1", "set network.wr_lan=rule", "set network.wr_lan.src=192.168.1.0/24",
          "set network.wr_dns6=rule", "set network.wr_dns6.mark=0x1")
    applied(b)
    assert b.get("firewall.wr_block_up") is None
    assert b.get("firewall.wr_block.dest") == "*" and b.get("firewall.wr_block.extra") is None   # written whole
    assert b.get("network.wr_lan.src") is None and b.get("network.wr_lan.in") == "lan"
    assert b.get("network.wr_dns6") == "rule6" and b.get("network.wr_dns6.mark") == "0x2600"


def test_sync_refuses_without_the_batch(tmp_path):
    b = fresh_router(tmp_path)
    rc, _, err = b.router("sync", TUNNELS="", UCI_BATCH="")
    assert rc == 1 and "UCI_BATCH is not set" in err
    assert b.get("firewall.wr_block") is None
