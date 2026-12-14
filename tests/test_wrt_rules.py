"""wgt/wrt/rules.py: the uci batch a router's sync gets (review 1795999646 M1). The script
itself is pinned (tests/golden/router/batch.txt), its numbers are router.sh's, and it applies
on any box, as uci batch takes it, without a line failing: fresh, already synced, an older
wrt's. What the box ends up with is tests/test_router_golden.py's."""

from __future__ import annotations

import pytest
from conftest import assert_golden
from openwrt.harness import OPENWRT, Box
from test_openwrt_shell import fresh_router

from wgt.wrt.rules import device_networks, router_constant, rules_batch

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
        rc, _, err = b._uci(["batch"], stdin=BATCH)
        assert rc == 0, err                       # the fake stops at a failed line: none may fail
    return b.show("network") + b.show("firewall")


def test_it_applies_on_a_fresh_box_and_again_the_same(tmp_path):
    b = fresh_router(tmp_path)
    once = applied(b)
    assert applied(b) == once
    rules = [x.split("=")[0] for x in b.show("firewall").splitlines() if x.endswith("=rule")]
    assert rules[:3] == ["firewall.wr_pucknet_ok", "firewall.wr_tun_ok", "firewall.wr_block"]
    # pucknet ahead of wrt's table, below its DNS rule: off the tunnels, kill switch or not
    assert b.get("network.wr_pucknet.dest") == "10.102.0.0/16" and b.get("network.wr_pucknet.lookup") == "main"
    assert int(b.get("network.wr_pucknet.priority")) < int(b.get("network.wr_dns.priority"))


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


# --- the tunnels (TUNNEL_BATCH) ---

from openwrt.harness import payload_tunnels  # noqa: E402
from test_box_helpers import VALS, sh  # noqa: E402
from test_router_golden import TWO  # noqa: E402

from wgt.wrt.rules import tunnel_batch, val, vals  # noqa: E402


def test_the_tunnel_batch_is_what_the_golden_says():
    assert_golden("router", "tunnel-batch.txt", tunnel_batch(payload_tunnels(TWO), str(OPENWRT)))


ODD = ("[Interface]\r\nPrivateKey = k1=  \r\nAddress=10.0.0.2/32 ,fd00::2/128,\r\nAddress = 10.0.0.3/32\r\n"
       "MTU = 1420\t\r\n[Peer]\r\nPublicKey = pk=\r\nPresharedKey = psk=\r\nEndpoint = [2001:db8::1]:51820\r\n"
       "AllowedIPs=0.0.0.0/0\r\nPersistentKeepaliveX = 9\r\n")


@pytest.mark.parametrize("key", ["PrivateKey", "Address", "MTU", "PublicKey", "PresharedKey", "Endpoint",
                                 "AllowedIPs", "PersistentKeepalive", "DNS"])
def test_val_and_vals_read_a_config_as_router_sh_does(tmp_path, key):
    with open(tmp_path / "t.conf", "w", newline="") as f:       # Path.write_text has no newline= before 3.10
        f.write(ODD)
    r = sh(f"val t.conf {key}; echo '--'; vals t.conf {key} || true", *VALS, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    one, _, many = r.stdout.partition("--\n")
    assert (one.rstrip("\n"), many.splitlines()) == (val(ODD, key), vals(ODD, key))


def test_an_ipv6_endpoint_a_preshared_key_and_no_device_network(tmp_path):
    batch = tunnel_batch([("wg_x", "", ODD)], str(OPENWRT))
    assert "set network.wg_x_peer.endpoint_host='2001:db8::1'" in batch
    assert "set network.wg_x_peer.endpoint_port='51820'" in batch
    assert "set network.wg_x_peer.preshared_key='psk='" in batch
    assert "set network.wg_x_peer.description='wrt: wg_x'" in batch          # no description: its name
    assert "persistent_keepalive" not in batch and "src_ip" not in batch     # neither in that config
    b = fresh_router(tmp_path)
    b.uci("add firewall zone", "rename firewall.@zone[2]=wr_tun_zone")
    for _ in range(2):
        rc, _, err = b._uci(["batch"], stdin=batch)
        assert rc == 0, err
    assert b.get("firewall.wr_tun_zone.network") == "wg_x" and b.get("firewall.wr_devnet_ssh") is None


def test_sync_refuses_a_tunnel_batch_without_a_tunnel_it_was_sent(tmp_path):
    b = fresh_router(tmp_path)
    rc, _, err = b.router("sync", TUNNELS=TWO, TUNNEL_BATCH=tunnel_batch(payload_tunnels(TWO)[:1], str(OPENWRT)))
    assert rc == 1 and "wrt-ctl's tunnels don't include wg_boba (nothing was changed)" in err
    assert b.get("network.wg_dengar_wp") is None and b.get("firewall.wr_block") is None
    assert not list((b.root / "etc/wrt/tunnels").iterdir())                # no config of it kept


def test_the_router_takes_every_device_network_once():
    confs = ["# device-network: 10.9.1.0/24\n[Interface]\n", "[Interface]\n",   # a provider's: nothing
             "# device-network: 10.9.2.0/24\n", "# device-network: 10.9.1.0/24\n"]
    assert device_networks(confs) == ["10.9.1.0/24", "10.9.2.0/24"]
    assert device_networks(["[Interface]\n"]) == []
