"""pucknet on an OpenWrt box: openwrt-lib.sh's owrt_pucknet and its undo, run through router.sh's
steps under the box's shell against the harness's fakes (uci, ubus, ...). The firewall's and
WireGuard's real behaviour, and the hotplug's ifstatus, are live (R.11b)."""

from __future__ import annotations

import base64
from pathlib import Path

from openwrt.harness import OPENWRT, REPO, Box, rooted

from wgt.ctl import pucknet

SECRET = base64.b64encode(bytes(range(32))).decode()


def fleet(**over) -> pucknet.Fleet:
    f = pucknet.Fleet(SECRET, slots={"fruit": pucknet.Slot(1), "nug": pucknet.Slot(2),
                                     "pi": pucknet.Slot(3, map=False)})
    for name, kw in over.items():
        for k, v in kw.items():
            setattr(f.slots[name], k, v)
    return f


def settings(f: pucknet.Fleet, name: str) -> dict:
    files = pucknet.box_files(f, name)
    return {"PUCKNET_KEY": files["key"].strip(), "PUCKNET_PSK": files["psk"].strip(),
            "PUCKNET_PEERS": files["peers"], "PUCKNET_PORT": pucknet.port(str(REPO))}


def box(tmp_path: Path, lan: str = "192.168.100.1/24") -> Box:
    b = Box(tmp_path)
    b.uci("set network.lan=interface", "set network.lan.device=br-lan", f"set network.lan.ipaddr={lan}",
          "set network.wan=interface", "add firewall zone", "set firewall.@zone[0].name=lan",
          "add firewall zone", "set firewall.@zone[1].name=wan", "add_list firewall.@zone[1].network=wan")
    b.write("etc/init.d/dropbear", (b.root / "etc/init.d/firewall").read_text(), 0o755)
    b.write("usr/local/sbin/pucknet", rooted((REPO / "appliances/pucknet/pucknet").read_text(), b.root), 0o755)
    return b


def test_a_box_gets_its_interface_peers_zone_map_hook_and_check(tmp_path):
    b = box(tmp_path)
    f = fleet()
    rc, _, err = b.router("pucknet", **settings(f, "nug"))
    assert rc == 0, err
    assert b.get("network.pucknet.proto") == "wireguard" and b.get("network.pucknet.listen_port") == "52100"
    assert b.get("network.pucknet.addresses") == "10.102.0.2/32"
    assert b.get("network.pucknet.private_key") == pucknet.private_key(f, 2)
    assert b.get("network.pucknet_1.public_key") == pucknet.slot_public_key(f, 1)
    assert b.get("network.pucknet_1.allowed_ips") == "10.102.0.1/32 10.102.1.0/24"
    assert b.get("network.pucknet_3.allowed_ips") == "10.102.0.3/32"                 # a Pi: its address only
    assert b.get("network.pucknet_1.preshared_key") == pucknet.psk(f)
    assert b.get("network.pucknet_4.public_key") == pucknet.slot_public_key(f, 4)    # a spare slot
    assert b.get("network.pucknet_none.type") == "unreachable"
    assert b.get("network.pucknet_none.target") == "10.102.0.0/16"
    assert (b.get("firewall.pn_zone.input"), b.get("firewall.pn_zone.network"), b.get("firewall.pn_zone.masq")) == \
        ("ACCEPT", "pucknet", "1")
    assert (b.get("firewall.pn_fwd_lan.src"), b.get("firewall.pn_fwd_lan.dest")) == ("lan", "pucknet")
    for z in ("wan", "lan"):
        assert (b.get(f"firewall.pn_port_{z}.src"), b.get(f"firewall.pn_port_{z}.dest_port")) == (z, "52100")
    nft = "usr/share/nftables.d/chain-pre"
    assert b.file(f"{nft}/dstnat/30-pucknet.nft") == \
        'iifname "pucknet" ip daddr 10.102.2.0/24 dnat ip prefix to 192.168.100.0/24\n'
    assert b.file(f"{nft}/forward/30-pucknet.nft") == \
        'iifname "pucknet" ct status dnat accept\niifname "pucknet" ct state new drop\n'
    assert b.file("etc/pucknet/key") == pucknet.private_key(f, 2) + "\n"
    assert oct((b.root / "etc/pucknet/key").stat().st_mode & 0o777) == "0o600"
    assert oct((b.root / "etc/pucknet").stat().st_mode & 0o777) == "0o700"
    assert b.file("etc/pucknet/peers") == pucknet.peers_text(f, "nug")
    hook = b.file("etc/hotplug.d/iface/95-pucknet")
    assert "/usr/local/sbin/pucknet join" in hook and "/usr/local/sbin/pucknet rejoin" in hook
    assert "ubus call network reload" in b.calls() and "ifup pucknet" not in b.calls()
    assert "ubus call network.interface.pucknet up" in b.calls()        # not up yet: brought up
    assert "/usr/local/sbin/pucknet watch\n    procd_set_param respawn" in b.file("etc/init.d/pucknet")
    assert "init.d/pucknet enable" in b.calls() and "init.d/pucknet restart" in b.calls()
    assert b.file("etc/crontabs/root") is None                  # quiet: no cron line each minute
    keep = b.file("lib/upgrade/keep.d/pucknet")
    for p in ("/etc/pucknet/", "/usr/local/sbin/pucknet", "/etc/hotplug.d/iface/95-pucknet",
              "/usr/share/nftables.d/chain-pre/dstnat/30-pucknet.nft", "/etc/init.d/pucknet", "/etc/rc.d/*pucknet"):
        assert p in keep
    assert b.get("dropbear.pn") is None                    # dropbear bound to nothing: it answers on pucknet already


def test_a_second_run_changes_nothing(tmp_path):
    b = box(tmp_path)
    b.router("pucknet", **settings(fleet(), "nug"))
    show = b.show("network") + b.show("firewall")
    rc, _, err = b.router("pucknet", **settings(fleet(), "nug"))
    assert rc == 0, err
    assert b.show("network") + b.show("firewall") == show


def test_the_switches_open_the_port_only_where_on(tmp_path):
    """R.12b: join off, the port dropped on the uplink; host off, dropped on the LAN (a stock
    LAN zone accepts all input, so no rule at all would leave it open)."""
    b = box(tmp_path)
    b.router("pucknet", **settings(fleet(nug={"join": False}), "nug"))
    assert b.get("firewall.pn_port_wan.target") == "DROP" and b.get("firewall.pn_port_lan.target") == "ACCEPT"
    b.router("pucknet", **settings(fleet(nug={"host": False}), "nug"))
    assert b.get("firewall.pn_port_wan.target") == "ACCEPT" and b.get("firewall.pn_port_lan.target") == "DROP"
    assert b.get("firewall.pn_port_lan.src") == "lan" and b.get("firewall.pn_port_lan.dest_port") == "52100"


def test_the_map_is_the_24_holding_the_boxs_address(tmp_path):
    b = box(tmp_path, lan="10.20.0.1/16")
    b.router("pucknet", **settings(fleet(), "fruit"))
    nft = b.file("usr/share/nftables.d/chain-pre/dstnat/30-pucknet.nft")
    assert "daddr 10.102.1.0/24 dnat ip prefix to 10.20.0.0/24" in nft


def test_the_map_follows_a_new_lan_address(tmp_path):
    b = box(tmp_path)
    b.router("pucknet", **settings(fleet(), "nug"))
    b.state(route="")
    rc, _, err = b.router("box-lan", "10.30.40.1/24")
    assert rc == 0, err
    assert "dnat ip prefix to 10.30.40.0/24" in b.file("usr/share/nftables.d/chain-pre/dstnat/30-pucknet.nft")


def test_ssh_answers_on_pucknet_when_dropbear_is_bound_to_the_lan(tmp_path):
    b = box(tmp_path)
    b.uci("add dropbear dropbear", "set dropbear.@dropbear[0].Interface=lan", "set dropbear.@dropbear[0].Port=2222")
    b.router("pucknet", **settings(fleet(), "nug"))
    assert (b.get("dropbear.pn.Interface"), b.get("dropbear.pn.Port")) == ("pucknet", "2222")


def test_wrts_hotplug_leaves_pucknet_alone():
    assert "wg_*|loopback|lan|pucknet) exit 0" in (OPENWRT / "router.sh").read_text()


def test_undo_takes_it_all_unless_tunnel_puck_is_still_here(tmp_path):
    b = box(tmp_path)
    b.uci("add dropbear dropbear", "set dropbear.@dropbear[0].Interface=lan")
    b.router("pucknet", **settings(fleet(), "nug"))
    b.write("usr/local/sbin/tunnel-puck-exit", "", 0o755)
    rc, _, err = b.router("undo")
    assert rc == 0 and "kept: pucknet" in err, err
    assert b.get("network.pucknet.proto") == "wireguard"
    (b.root / "usr/local/sbin/tunnel-puck-exit").unlink()
    rc, _, err = b.router("undo")
    assert rc == 0, err
    assert "pucknet" not in b.show("network") and "pn_" not in b.show("firewall") and b.get("dropbear.pn") is None
    for p in ("etc/pucknet", "usr/local/sbin/pucknet", "etc/hotplug.d/iface/95-pucknet",
              "usr/share/nftables.d/chain-pre/dstnat/30-pucknet.nft",
              "usr/share/nftables.d/chain-pre/forward/30-pucknet.nft", "lib/upgrade/keep.d/pucknet"):
        assert not (b.root / p).exists(), p
    assert not (b.root / "etc/init.d/pucknet").exists() and "init.d/pucknet disable" in b.calls()


def test_no_helper_no_setup(tmp_path):
    b = box(tmp_path)
    (b.root / "usr/local/sbin/pucknet").unlink()
    rc, _, err = b.router("pucknet", **settings(fleet(), "nug"))
    assert rc == 1 and "pucknet is missing" in err


def test_a_run_that_changes_nothing_never_restarts_pucknet(tmp_path):
    """Seen on mcnugget: each sync ran ifup pucknet, which takes it down and up even
    unchanged, so a box joined through it lost the link (and, its keepalive gone, didn't
    come back). Now a reload (netifd restarts only a changed config), and up only when down."""
    b = box(tmp_path)
    b.router("pucknet", **settings(fleet(), "nug"))
    (b.root / "state/up").mkdir(parents=True, exist_ok=True)
    (b.root / "state/up/pucknet").write_text("")
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router("pucknet", **settings(fleet(), "nug"))
    assert rc == 0, err
    calls = b.calls()
    assert "ifup pucknet" not in calls and "ubus call network.interface.pucknet up" not in calls
    assert "ifdown pucknet" not in calls


def test_pucknet_right_after_init_waits_for_the_network_restart(tmp_path):
    """init's restart, which gives netifd WireGuard, is still under way when tpk-ctl goes on to pucknet."""
    b = box(tmp_path)
    b.state(**{"no-wireguard": "4"})
    rc, _, err = b.router("pucknet", **settings(fleet(), "nug"))
    assert rc == 0, err
    assert err.count("waiting for the network to restart") == 1
    assert b.get("network.pucknet.proto") == "wireguard"


def test_pucknet_with_no_wireguard_installed_stops_at_once(tmp_path):
    b = box(tmp_path)
    b.state(**{"no-wireguard": "999", "apk-missing": "kmod-wireguard"})
    rc, _, err = b.router("pucknet", **settings(fleet(), "nug"))
    assert rc != 0 and "no WireGuard here (init installs it)" in err and "sleep 2" not in b.calls()
