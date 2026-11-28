"""What runs on an OpenWrt box, run: openwrt-lib.sh with router.sh, and the wrt helper,
under BusyBox sh (dash when BusyBox isn't here) against fakes for uci, iwinfo, ubus, ip,
wg and the rest (tests/openwrt/harness.py). Plus sh -n and shellcheck for every script
under appliances/ (shellcheck where it's installed: CI installs it)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from openwrt.harness import OPENWRT, REPO, SHELL, TPK, Box

SCRIPTS = sorted([*OPENWRT.glob("*.sh"), OPENWRT / "wrt", *TPK.glob("*.sh"), TPK / "tunnel-puck-exit",
                  TPK / "tunnel-puck-port"])


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: str(p.relative_to(REPO)))
def test_each_script_parses(script):
    r = subprocess.run([*SHELL, "-n", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck isn't installed (CI installs it)")
def test_shellcheck():
    # -S warning: errors and warnings; style notes aren't the bar. POSIX sh (OpenWrt's ash).
    # SC2034 (assigned, never used) is left out: each script is streamed with its siblings
    # (ids.sh, puck-lib.sh, openwrt-lib.sh, the target's), so what one sets another reads.
    r = subprocess.run(["shellcheck", "-s", "sh", "-S", "warning", "-e", "SC2034", *map(str, SCRIPTS)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


# --- the wrt helper: the kill switch ---

def router_with(tmp_path: Path, tunnels: int = 1, killswitch: str = "0") -> Box:
    """A router as wrt's sync leaves it: the kill switch's rules (wr_block off or on, wr_bypass
    the other way), and <tunnels> tunnels of wrt's (wg_t1 ...)."""
    b = Box(tmp_path)
    on = killswitch == "1"
    b.uci("set firewall.wr_tun_ok=rule", "set firewall.wr_tun_ok.target=ACCEPT",
          "set firewall.wr_block=rule", f"set firewall.wr_block.enabled={1 if on else 0}",
          "set firewall.wr_bypass=forwarding", f"set firewall.wr_bypass.enabled={0 if on else 1}")
    for n in range(1, tunnels + 1):
        b.uci(f"set network.wg_t{n}=interface", f"set network.wg_t{n}.proto=wireguard",
              f"set network.wg_t{n}_peer=wireguard_wg_t{n}", f"set network.wg_t{n}_peer.description='wrt: t{n}'")
    b.install_helper()
    return b


def ks(b: Box) -> str:
    return f"block={b.get('firewall.wr_block.enabled')} bypass={b.get('firewall.wr_bypass.enabled')}"


def test_killswitch_on_with_a_tunnel_is_on(tmp_path):
    b = router_with(tmp_path)
    rc, out, err = b.wrt("killswitch", "on")
    assert rc == 0, err
    assert ks(b) == "block=1 bypass=0" and "kill switch on" in err
    assert b.file("etc/wrt/killswitch") == "on\n"


def test_killswitch_on_with_no_tunnels_is_held_off(tmp_path):
    """M8/H8's design: with nothing to go through, on would block the LAN unseen."""
    b = router_with(tmp_path, tunnels=0)
    rc, _, err = b.wrt("killswitch", "on")
    assert rc == 0 and ks(b) == "block=0 bypass=1" and "held off" in err
    assert b.file("etc/wrt/killswitch") == "on\n"
    _, out, _ = b.wrt("status")
    assert "KILLSWITCH=off" in out and "KILLSWITCH_SET=on" in out


def test_killswitch_apply_follows_the_tunnels(tmp_path):
    """sync runs killswitch apply: the choice comes back with the first tunnel, and the last
    one gone holds it off again."""
    b = router_with(tmp_path, tunnels=0)
    b.wrt("killswitch", "on")
    b.uci("set network.wg_t1=interface", "set network.wg_t1_peer=wireguard_wg_t1",
          "set network.wg_t1_peer.description='wrt: t1'")
    rc, _, err = b.wrt("killswitch", "apply")
    assert rc == 0 and ks(b) == "block=1 bypass=0" and "on again" in err
    b.uci("delete network.wg_t1", "delete network.wg_t1_peer")
    b.wrt("killswitch", "apply")
    assert ks(b) == "block=0 bypass=1"


def test_killswitch_off_is_off_whatever_the_tunnels(tmp_path):
    b = router_with(tmp_path, killswitch="1")
    b.wrt("killswitch", "off")
    assert ks(b) == "block=0 bypass=1" and b.file("etc/wrt/killswitch") == "off\n"


def test_no_choice_saved_yet_keeps_the_rules_state(tmp_path):
    """A router from before the choice was kept (no /etc/wrt/killswitch): its rules' state is it."""
    b = router_with(tmp_path, killswitch="1")
    b.wrt("killswitch", "apply")
    assert ks(b) == "block=1 bypass=0"


# --- the wrt helper: use ---

def test_use_brings_one_up_and_the_others_down(tmp_path):
    b = router_with(tmp_path, tunnels=2)
    b.up("wg_t2")
    rc, _, err = b.wrt("use", "wg_t1")
    assert rc == 0, err
    assert b.is_up("wg_t1") and not b.is_up("wg_t2")
    assert b.file("etc/wrt/active") == "wg_t1\n"


def test_use_takes_down_a_rival_that_takes_the_default_route(tmp_path):
    """Another WireGuard interface with the whole internet in its peer (routes allowed) would
    pull the router's traffic into another VPN: down, its settings unchanged."""
    b = router_with(tmp_path)
    b.uci("set network.vpn=interface", "set network.vpn.proto=wireguard", "set network.vpn_p=wireguard_vpn",
          "set network.vpn_p.route_allowed_ips=1", "add_list network.vpn_p.allowed_ips=0.0.0.0/0",
          "set network.lan=interface")
    b.up("vpn")
    b.wrt("use", "wg_t1")
    assert not b.is_up("vpn") and b.get("network.vpn.proto") == "wireguard"


def test_use_leaves_a_wireguard_interface_that_routes_one_network(tmp_path):
    b = router_with(tmp_path)
    b.uci("set network.home=interface", "set network.home.proto=wireguard", "set network.home_p=wireguard_home",
          "set network.home_p.route_allowed_ips=1", "add_list network.home_p.allowed_ips=10.0.0.0/24")
    b.up("home")
    b.wrt("use", "wg_t1")
    assert b.is_up("home")


def test_use_refuses_a_tunnel_that_isnt_wrts(tmp_path):
    b = router_with(tmp_path)
    b.uci("set network.wg_mine=interface", "set network.wg_mine_peer=wireguard_wg_mine",
          "set network.wg_mine_peer.description='made by hand'")
    rc, _, err = b.wrt("use", "wg_mine")
    assert rc == 1 and "no tunnel wg_mine" in err


# --- router.sh sync: a config becomes a tunnel ---

CONF = """# wireguard-tools client: warp.r1 on dengar
# exit: this server -> Cloudflare WARP
[Interface]
PrivateKey = cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA=
Address = 10.77.1.5/32, fd00::5/128
DNS = 1.1.1.1
MTU = 1280

[Peer]
PublicKey = cHVibGlja2V5cHVibGlja2V5cHVibGlja2V5cHViMDA=
Endpoint = dengar.example:51820
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 25
"""


def fresh_router(tmp_path: Path) -> Box:
    """A router as OpenWrt ships it, enough for sync: a LAN and a wan zone."""
    b = Box(tmp_path)
    b.uci("set network.lan=interface", "set network.lan.device=br-lan", "set network.wan=interface",
          "add firewall zone", "set firewall.@zone[0].name=lan", "add firewall zone", "set firewall.@zone[1].name=wan",
          "add_list firewall.@zone[1].network=wan", "add firewall rule", "set firewall.@rule[0].name=Allow-Ping")
    b.state(route="default via 192.168.3.1 dev phy0-sta0\n")
    b.install_helper()
    return b


def test_sync_makes_the_tunnel_and_the_kill_switch_rules_first(tmp_path):
    b = fresh_router(tmp_path)
    rc, out, err = b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}")
    assert rc == 0, err
    assert b.get("network.wg_dengar_wp.proto") == "wireguard" and b.get("network.wg_dengar_wp.auto") == "0"
    assert b.get("network.wg_dengar_wp.addresses") == "10.77.1.5/32 fd00::5/128"
    assert b.get("network.wg_dengar_wp_peer.endpoint_host") == "dengar.example"
    assert b.get("network.wg_dengar_wp_peer.description") == "wrt: dengar.warp.r1"
    # The private key went through uci batch's stdin, never a command line.
    assert b.get("network.wg_dengar_wp.private_key").startswith("cHJpdmF0")
    assert not any("private_key" in c and c.startswith("uci set") for c in b.calls())
    # wr_tun_ok then wr_block, the firewall's first two rules; the kill switch as it was (off).
    rules = [s["name"] for s in b.committed("firewall") if s["type"] == "rule"]
    assert rules[:2] == ["wr_tun_ok", "wr_block"] and "Allow-Ping" not in rules[:2]
    assert b.get("firewall.wr_block.enabled") == "0"
    assert "tunnels: wg_dengar_wp" in err


def test_sync_again_changes_nothing(tmp_path):
    b = fresh_router(tmp_path)
    payload = f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}"
    b.router("sync", TUNNELS=payload)
    before = (b.show("network"), b.show("firewall"))
    rc, _, err = b.router("sync", TUNNELS=payload)
    assert rc == 0, err
    assert (b.show("network"), b.show("firewall")) == before


def test_sync_with_no_configs_takes_the_tunnels_off_and_holds_the_kill_switch_off(tmp_path):
    b = fresh_router(tmp_path)
    b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}")
    b.wrt("killswitch", "on")
    assert b.get("firewall.wr_block.enabled") == "1"
    rc, _, err = b.router("sync", TUNNELS="")
    assert rc == 0, err
    assert b.get("network.wg_dengar_wp") is None and b.get("firewall.wr_block.enabled") == "0"
    assert b.file("etc/wrt/killswitch") == "on\n"          # the choice is kept for the next tunnel


# --- the hotplug hook: the tunnel in use comes back with an uplink ---

def hook(b: Box, action: str, iface: str):
    return b._run([*SHELL, str(b.root / "etc/hotplug.d/iface/91-wrt")], extra={"ACTION": action, "INTERFACE": iface})


def synced(tmp_path: Path) -> Box:
    b = fresh_router(tmp_path)
    b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\\n{CONF}")
    b.wrt("use", "wg_dengar_wp")
    b._run(["ifdown", "wg_dengar_wp"])           # its endpoint didn't resolve at boot, say
    return b


def test_hotplug_brings_the_tunnel_in_use_back_when_an_uplink_comes_up(tmp_path):
    b = synced(tmp_path)
    assert not b.is_up("wg_dengar_wp")
    hook(b, "ifup", "wwan")
    assert b.is_up("wg_dengar_wp")


def test_hotplug_leaves_it_down_when_wrt_tunnel_is_stopped_or_for_a_tunnel_or_lan(tmp_path):
    b = synced(tmp_path)
    for action, iface in (("ifup", "lan"), ("ifup", "wg_other"), ("ifdown", "wwan")):
        hook(b, action, iface)
        assert not b.is_up("wg_dengar_wp"), (action, iface)
    b.wrt("down")                                  # wrt-tunnel's Stop
    hook(b, "ifup", "wwan")
    assert not b.is_up("wg_dengar_wp")
