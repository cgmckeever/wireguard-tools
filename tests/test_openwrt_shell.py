"""What runs on an OpenWrt box, run: openwrt-lib.sh with router.sh, and the wrt helper,
under BusyBox sh (dash when BusyBox isn't here) against fakes for uci, iwinfo, ubus, ip,
wg and the rest (tests/openwrt/harness.py). Plus sh -n and shellcheck for every script
under appliances/ (shellcheck where it's installed: CI installs it)."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from openwrt.harness import OPENWRT, REPO, SHELL, TPK, Box, rooted

SCRIPTS = sorted([*OPENWRT.glob("*.sh"), OPENWRT / "wrt", *TPK.glob("*.sh"), TPK / "tunnel-puck-exit",
                  TPK / "tunnel-puck-gateway", OPENWRT / "owrt-port", REPO / "appliances" / "pucknet" / "pucknet"])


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


def test_use_takes_a_tunnel_name_as_it_is_never_a_pattern(tmp_path):
    """use 'wg_.*' (the CLI, or LuCI's wrt use *) matched every tunnel, took them all down,
    and left the LAN with no internet under the kill switch."""
    b = router_with(tmp_path, tunnels=2, killswitch="1")
    b.wrt("use", "wg_t1")
    rc, _, err = b.wrt("use", "wg_.*")
    assert rc != 0 and "no tunnel wg_.*" in err, err
    assert (b.file("etc/wrt/active") or "").strip() == "wg_t1"


def test_a_split_tunnel_in_use_holds_the_kill_switch_off_and_a_full_one_brings_it_back(tmp_path):
    """The kill switch follows the tunnel in use: a split one (AllowedIPs short of the whole
    internet) holds it off, since the rest is meant to go straight out; a full one, or none
    in use, brings back the choice. The choice itself stays on."""
    b = router_with(tmp_path, tunnels=2, killswitch="1")
    b.uci("add_list network.wg_t1_peer.allowed_ips=192.168.101.0/24",
          "add_list network.wg_t1_peer.allowed_ips=10.9.8.0/24",
          "add_list network.wg_t2_peer.allowed_ips=0.0.0.0/0", "add_list network.wg_t2_peer.allowed_ips=::/0")
    b.wrt("killswitch", "on")
    rc, _, err = b.wrt("use", "wg_t1")
    assert rc == 0, err
    assert ks(b) == "block=0 bypass=1" and "split tunnel" in err and "192.168.101.0/24, 10.9.8.0/24" in err
    _, out, _ = b.wrt("status")
    assert "KILLSWITCH=off" in out and "KILLSWITCH_SET=on" in out and "KILLSWITCH_HELD=split" in out
    assert "SPLIT wg_t1 192.168.101.0/24, 10.9.8.0/24" in out and "SPLIT wg_t2" not in out
    rc, _, err = b.wrt("use", "wg_t2")
    assert rc == 0 and ks(b) == "block=1 bypass=0" and "on again" in err
    b.wrt("use", "wg_t1")
    b.wrt("use", "none")
    assert ks(b) == "block=1 bypass=0" and b.file("etc/wrt/killswitch") == "on\n"


def test_killswitch_on_while_a_split_tunnel_is_in_use_is_held_off_and_says_why(tmp_path):
    b = router_with(tmp_path, tunnels=1)
    b.uci("add_list network.wg_t1_peer.allowed_ips=192.168.101.0/24")
    b.wrt("killswitch", "off")
    b.wrt("use", "wg_t1")
    rc, _, err = b.wrt("killswitch", "on")
    assert rc == 0 and ks(b) == "block=0 bypass=1" and "a split tunnel" in err
    assert b.file("etc/wrt/killswitch") == "on\n"


def test_picking_a_full_tunnel_turns_the_kill_switch_on_and_off_by_hand_holds_till_the_next_pick(tmp_path):
    """use (the page's Start) of a full tunnel means protect me: the kill switch goes on, as
    the choice. Off by hand after (a hotel's login page) holds while up brings the same one
    back (boot, an uplink back), until a tunnel is picked again."""
    b = router_with(tmp_path, tunnels=1)
    b.uci("add_list network.wg_t1_peer.allowed_ips=0.0.0.0/0")
    b.wrt("killswitch", "off")
    rc, _, err = b.wrt("use", "wg_t1")
    assert rc == 0 and ks(b) == "block=1 bypass=0" and b.file("etc/wrt/killswitch") == "on\n", err
    b.wrt("killswitch", "off")
    b.wrt("down")
    b.wrt("up")
    assert ks(b) == "block=0 bypass=1" and b.file("etc/wrt/killswitch") == "off\n"
    b.wrt("use", "wg_t1")
    assert ks(b) == "block=1 bypass=0"


def test_picking_a_split_tunnel_leaves_the_choice_alone(tmp_path):
    b = router_with(tmp_path, tunnels=1)
    b.uci("add_list network.wg_t1_peer.allowed_ips=192.168.101.0/24")
    b.wrt("killswitch", "off")
    b.wrt("use", "wg_t1")
    assert ks(b) == "block=0 bypass=1" and b.file("etc/wrt/killswitch") == "off\n"


# --- the wrt helper: use ---

def test_use_brings_one_up_and_the_others_down(tmp_path):
    b = router_with(tmp_path, tunnels=2)
    b.up("wg_t2")
    rc, _, err = b.wrt("use", "wg_t1")
    assert rc == 0, err
    assert b.is_up("wg_t1") and not b.is_up("wg_t2")
    assert b.file("etc/wrt/active") == "wg_t1\n"


def test_use_none_takes_them_all_down_and_up_then_brings_none_back(tmp_path):
    """M7: use none forgets the choice (LuCI's Stop); up (System > Startup's Start, and boot)
    then brings nothing up. down keeps the choice, and up brings it back."""
    b = router_with(tmp_path, tunnels=2)
    b.wrt("use", "wg_t1")
    rc, _, err = b.wrt("use", "none")
    assert rc == 0, err
    assert not b.is_up("wg_t1") and not b.is_up("wg_t2") and b.file("etc/wrt/active") == "none\n"
    b.wrt("up")
    assert not b.is_up("wg_t1") and not b.is_up("wg_t2")
    b.wrt("use", "wg_t2")
    b.wrt("down")
    assert not b.is_up("wg_t2") and b.file("etc/wrt/active") == "wg_t2\n"
    rc, _, err = b.wrt("up")
    assert rc == 0, err
    assert b.is_up("wg_t2") and not b.is_up("wg_t1")


def test_use_says_nothing_extra_when_sigpipe_is_ignored(tmp_path):
    """LuCI's Start runs wrt through rpcd, which ignores SIGPIPE: a shell function piped into a
    grep that quits early then prints "write error" lines, which the page shows."""
    b = router_with(tmp_path, tunnels=3)
    script = str(b.root / "usr/local/sbin/wrt")
    rc, _, err = b._run([*SHELL, "-c", f"trap '' PIPE; exec {' '.join(SHELL)} {script} use wg_t1"])
    assert rc == 0, err
    assert "error" not in err.lower() and b.is_up("wg_t1")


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


@pytest.mark.parametrize("exit_line, path", [
    ("par-fr = Paris, France (Proton) (jump -> Cloudflare WARP)",
     "LAN -> dengar -> Paris, France (Proton, par-fr) -> WARP"),
    ("chi-us = Chicago, IL (jump, no WARP)", "LAN -> dengar -> Chicago, IL (chi-us)"),
    ("frui-p = fruit, puck's LAN (puck) (jump for 10.101.2.0/24 only, no WARP)",
     "LAN -> dengar -> fruit, puck's LAN (puck, frui-p, some routes)"),
])
def test_a_jumps_path_joins_its_code_to_the_providers_brackets(tmp_path, exit_line, path):
    """status's PATH: the server, the jump as its "# exit:" line names it, the code inside
    the provider's brackets ("Paris, France (Proton, par-fr)"), never two pairs."""
    b = fresh_router(tmp_path)
    warp = exit_line.endswith("WARP)") and "Cloudflare" in exit_line
    name = ("warp." if warp else "") + exit_line.split(" ")[0] + ".r1"
    conf = CONF.replace("# wireguard-tools client: warp.r1 on dengar", f"# wireguard-tools client: {name} on dengar")
    conf = conf.replace("# exit: this server -> Cloudflare WARP", f"# exit: {exit_line}")
    rc, _, err = b.router("sync", TUNNELS=f"@@@ wg_dengar_j dengar.{name}\n{conf}")
    assert rc == 0, err
    rc, out, err = b.wrt("status")
    assert rc == 0, err
    assert f"PATH wg_dengar_j {path}" in out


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
    # wr_pucknet_ok, wr_tun_ok then wr_block, the firewall's first three rules; the kill switch as it was (off).
    rules = [s["name"] for s in b.committed("firewall") if s["type"] == "rule"]
    assert rules[:3] == ["wr_pucknet_ok", "wr_tun_ok", "wr_block"] and "Allow-Ping" not in rules[:3]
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


def test_sync_succeeds_with_a_foreign_wireguard_interface_listed_last(tmp_path):
    """H1: tunnels()'s loop ended on a failed grep for a wg_* that isn't wrt's, and under set -e
    dash ended sync there (mine=$(tunnels)), the uci changes reverted. BusyBox ash carries on,
    so this catches it where the harness runs dash."""
    b = fresh_router(tmp_path)
    payload = f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}"
    b.router("sync", TUNNELS=payload)
    b.uci("set network.wg_zz=interface", "set network.wg_zz.proto=wireguard",
          "set network.wg_zz_peer=wireguard_wg_zz", "set network.wg_zz_peer.description='mine'")
    assert b.show("network").rstrip().split("\n")[-1].startswith("network.wg_zz")
    rc, _, err = b.router("sync", TUNNELS=payload)
    assert rc == 0, err
    assert b.get("network.wg_dengar_wp.proto") == "wireguard" and b.get("network.wg_zz.proto") == "wireguard"
    rc, out, err = b.wrt("status")
    assert rc == 0, err
    assert "TUNNEL wg_dengar_wp" in out and "wg_zz" not in out.replace("network.wg_zz", "")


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


# --- Wi-Fi (W1): the box's list, Travelmate, the router's own stations ---

IW_CLIENT = """phy0-sta0 ESSID: "{ssid}"
          Mode: Client  Channel: 11 (2.462 GHz)
"""


def wifi_box(tmp_path: Path, connected_to: str = "") -> Box:
    """Two radios (radio0 2.4 GHz, radio1 5 GHz), Travelmate installed, a LAN and a wan zone;
    with <connected_to>, the 2.4 GHz radio's station is on that network now (the uplink)."""
    b = fresh_router(tmp_path)
    b.uci("set wireless.radio0=wifi-device", "set wireless.radio0.band=2g",
          "set wireless.radio1=wifi-device", "set wireless.radio1.band=5g",
          "set travelmate.global=travelmate")
    if connected_to:
        b.state(iwinfo=IW_CLIENT.format(ssid=connected_to), route="default via 192.168.3.1 dev phy0-sta0\n")
    return b


def wifi(b: Box, step: str, **settings: str):
    return b.router(f"wifi-{step}", **settings)


def sections(b: Box, pkg: str, prefix: str):
    return sorted(s["name"] for s in b.committed(pkg) if s["name"].startswith(prefix))


def test_sync_makes_the_boxs_stations_and_entries_and_never_puts_a_key_on_a_command_line(tmp_path):
    b = wifi_box(tmp_path)
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    assert rc == 0, err
    assert sections(b, "wireless", "owrt_sta_") == ["owrt_sta_1_radio0", "owrt_sta_1_radio1",
                                                    "owrt_sta_2_radio0", "owrt_sta_2_radio1"]
    assert sections(b, "travelmate", "owrt_up_") == ["owrt_up_1_radio0", "owrt_up_1_radio1",
                                                     "owrt_up_2_radio0", "owrt_up_2_radio1"]
    assert b.get("wireless.owrt_sta_1_radio0.key") == "correct-horse"
    assert b.get("wireless.owrt_sta_2_radio0.encryption") == "none" and b.get("wireless.owrt_sta_2_radio0.key") is None
    assert not any("correct-horse" in c for c in b.calls()), "a password on a command line"
    assert b.get("travelmate.global.trm_enabled") == "1"


def test_a_password_with_quotes_arrives_as_it_is(tmp_path):
    b = wifi_box(tmp_path)
    pw = "it's \"quoted\" \\ $x"
    rc, _, err = wifi(b, "sync", WIFI_LIST=f"Bespin::{pw}")
    assert rc == 0, err
    assert b.get("wireless.owrt_sta_1_radio0.key") == pw


def test_a_renumbered_network_keeps_nothing_of_the_one_before(tmp_path):
    """Bespin (a password) was 1, Cafe (open) 2; the other way round now: 1 is open, no stale key."""
    b = wifi_box(tmp_path)
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    b.uci("set wireless.owrt_sta_1_radio0.bssid=aa:bb:cc:dd:ee:ff")          # Travelmate's, say
    rc, _, err = wifi(b, "sync", WIFI_LIST="Cafe::\nBespin::correct-horse")
    assert rc == 0, err
    assert b.get("wireless.owrt_sta_1_radio0.ssid") == "Cafe"
    assert b.get("wireless.owrt_sta_1_radio0.key") is None and b.get("wireless.owrt_sta_1_radio0.bssid") is None
    assert b.get("wireless.owrt_sta_2_radio0.key") == "correct-horse"


def test_an_empty_list_is_refused_and_changes_nothing(tmp_path):
    b = wifi_box(tmp_path)
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    before = (b.show("wireless"), b.show("travelmate"))
    rc, _, err = wifi(b, "sync", WIFI_LIST="")
    assert rc == 1 and "wifi remove all" in err
    assert (b.show("wireless"), b.show("travelmate")) == before


def test_the_routers_own_station_is_used_and_its_other_entries_go_off_then_back(tmp_path):
    """The router had a station for Bespin and Travelmate entries for Bespin and MedallionNet:
    the list (Bespin) is joined through the router's own station, MedallionNet's entry is off
    while the list is in charge, and remove all puts both back as they were."""
    b = wifi_box(tmp_path, connected_to="Bespin")
    b.uci("set network.wwan=interface", "set wireless.trm_uplink4=wifi-iface", "set wireless.trm_uplink4.device=radio0",
          "set wireless.trm_uplink4.mode=sta", "set wireless.trm_uplink4.ssid=Bespin",
          "set wireless.trm_uplink4.network=wwan", "set wireless.trm_uplink4.disabled=0",
          "add travelmate uplink", "set travelmate.@uplink[0].device=radio0", "set travelmate.@uplink[0].ssid=Bespin",
          "set travelmate.@uplink[0].enabled=1",
          "add travelmate uplink", "set travelmate.@uplink[1].device=radio0",
          "set travelmate.@uplink[1].ssid=MedallionNet", "set travelmate.@uplink[1].enabled=1")
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    assert rc == 0, err
    assert "owrt_sta_1_radio0" not in sections(b, "wireless", "owrt_sta_")       # the router's own, as it is
    assert b.get("wireless.trm_uplink4.ssid") == "Bespin" and b.get("travelmate.global.trm_iface") == "wwan"
    # Its own entry for Bespin (listed) is used, on, with none of the box's beside it (Travelmate
    # pairs a station with the first entry for it: found on fruitsalad); MedallionNet's is off.
    assert b.get("travelmate.@uplink[0].enabled") == "1" and b.get("travelmate.@uplink[1].enabled") == "0"
    assert "owrt_up_1_radio0" not in sections(b, "travelmate", "owrt_up_")
    b.state(iwinfo="", route="default via 192.168.1.1 dev eth1\n")              # on ethernet now
    rc, _, err = wifi(b, "remove", WIFI_SSID="all")
    assert rc == 0, err
    assert b.get("travelmate.@uplink[0].enabled") == "1" and b.get("travelmate.@uplink[1].enabled") == "1"
    assert b.get("wireless.trm_uplink4.disabled") == "0" and b.get("travelmate.global.trm_enabled") == "0"
    assert b.file("etc/owrt/uplinks-was") is None


def test_remove_refuses_the_network_that_is_the_uplink_alone_or_with_all(tmp_path):
    b = wifi_box(tmp_path, connected_to="Bespin")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    before = b.show("wireless")
    for target in ("Bespin", "all"):
        rc, _, err = wifi(b, "remove", WIFI_SSID=target)
        assert rc == 1 and "uplink right now" in err and b.show("wireless") == before, target
    rc, _, err = wifi(b, "remove", WIFI_SSID="Cafe")
    assert rc == 0 and "owrt_sta_2_radio0" not in sections(b, "wireless", "owrt_sta_")


def test_an_ssid_with_a_colon_is_seen_as_connected(tmp_path):
    b = wifi_box(tmp_path, connected_to="Cafe: 5G")
    wifi(b, "sync", WIFI_LIST="Cafe: 5G::")
    rc, out, err = wifi(b, "list")
    assert rc == 0, err
    assert "Cafe: 5G  (connected: the uplink)" in out
    rc, _, err = wifi(b, "remove", WIFI_SSID="Cafe: 5G")
    assert rc == 1 and "uplink right now" in err


def test_a_network_no_longer_listed_goes_unless_its_the_uplink(tmp_path):
    b = wifi_box(tmp_path, connected_to="Bespin")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    rc, _, err = wifi(b, "sync", WIFI_LIST="Cafe::")
    assert rc == 0, err
    names = {b.get(f"wireless.{s}.ssid") for s in sections(b, "wireless", "owrt_sta_")}
    assert names == {"Bespin", "Cafe"} and "kept Wi-Fi 'Bespin'" in err       # Bespin: the uplink right now
    # ... and its number: Cafe, the list's first, is numbered around it (else made over it).
    assert b.get("wireless.owrt_sta_1_radio0.ssid") == "Bespin" and b.get("wireless.owrt_sta_2_radio0.ssid") == "Cafe"


# --- access points (ap.conf) ---

def test_aps_go_on_the_radio_the_uplink_isnt_on_and_its_uplink_entries_go(tmp_path):
    b = wifi_box(tmp_path, connected_to="Bespin")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    b.uci("set wireless.owrt_sta_1_radio0.disabled=0")                          # Travelmate's station in use
    rc, _, err = b.router("ap-sync", AP_LIST="home::12345678\nguest::@5g")
    assert rc == 0, err
    assert sections(b, "wireless", "owrt_ap_") == ["owrt_ap_1_radio1", "owrt_ap_2_radio1"]
    assert b.get("wireless.owrt_ap_1_radio1.key") == "12345678"
    assert b.get("wireless.owrt_ap_2_radio1.encryption") == "none"              # guest::@5g: open, 5 GHz only
    assert b.get("wireless.owrt_ap_1_radio1.disabled") is None and b.get("wireless.owrt_ap_2_radio1.disabled") == "1"
    assert "owrt_up_1_radio1" not in sections(b, "travelmate", "owrt_up_")       # radio1 isn't a client radio now
    assert not any("12345678" in c for c in b.calls()) and not list((b.root / "tmp").iterdir())


def test_wifi_sync_keeps_off_a_radio_that_carries_the_aps(tmp_path):
    b = wifi_box(tmp_path, connected_to="Bespin")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    b.uci("set wireless.owrt_sta_1_radio0.disabled=0")
    b.router("ap-sync", AP_LIST="home::12345678")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    assert sections(b, "travelmate", "owrt_up_") == ["owrt_up_1_radio0"]


def test_one_radio_shares_it_and_says_so(tmp_path):
    b = fresh_router(tmp_path)
    b.uci("set wireless.radio0=wifi-device", "set wireless.radio0.band=2g", "set travelmate.global=travelmate")
    b.state(iwinfo=IW_CLIENT.format(ssid="Bespin"))
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    rc, _, err = b.router("ap-sync", AP_LIST="McNuggets::12345678")
    assert rc == 0 and sections(b, "wireless", "owrt_ap_") == ["owrt_ap_1_radio0"] and "one radio here" in err


def test_the_routers_own_ap_is_taken_in_hand_and_put_back_exactly(tmp_path):
    b = wifi_box(tmp_path)
    b.uci("set wireless.default_radio0=wifi-iface", "set wireless.default_radio0.device=radio1",
          "set wireless.default_radio0.mode=ap", "set wireless.default_radio0.ssid=OpenWrt",
          "set wireless.default_radio0.disabled=1")
    before = b.show("wireless")
    b.router("ap-sync", AP_LIST="home::12345678\nOpenWrt::")
    assert b.file("etc/owrt/aps-was") == "default_radio0 1\n"
    rc, _, err = b.router("ap-sync", AP_LIST="")
    assert rc == 0, err
    assert b.show("wireless") == before and b.file("etc/owrt/aps-was") is None


# --- M12: a bad config never replaces a working tunnel ---

def test_a_bad_config_stops_the_sync_with_the_tunnels_as_they_were(tmp_path):
    b = fresh_router(tmp_path)
    b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}")
    before = (b.show("network"), b.show("firewall"))
    for bad in (CONF.replace("Endpoint = dengar.example:51820\n", ""),
                CONF.replace("PublicKey = cHVibGlja2V5cHVibGlja2V5cHVibGlja2V5cHViMDA=", "PublicKey = nope"),
                CONF.replace("AllowedIPs = 0.0.0.0/0, ::/0\n", "")):
        rc, _, err = b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{bad}")
        assert rc == 1 and "won't do" in err and "nothing was changed" in err, err
        assert (b.show("network"), b.show("firewall")) == before


# A plain config's comment has a ' ("this server's IP", render.py): only the settings and the
# header line reach uci, so that comment is fine, and a ' in either is still refused, here
# and in wrt-ctl's check before sending (found on glmini1, 2026-11-29).
HOST_CONF = CONF.replace("# exit: this server -> Cloudflare WARP", "# exit: this server's IP (no WARP)")
QUOTED = (CONF.replace("DNS = 1.1.1.1", "DNS = 1.1.1.1'"),
          CONF.replace("client: warp.r1 on dengar", "client: warp.r1 on dengar's"))


def test_a_quote_in_a_comment_syncs_one_in_a_setting_or_the_header_does_not(tmp_path):
    b = fresh_router(tmp_path)
    rc, _, err = b.router("sync", TUNNELS=f"@@@ wg_dengar dengar.r1\n{HOST_CONF}")
    assert rc == 0, err
    assert "wg_dengar" in b.show("network")
    before = (b.show("network"), b.show("firewall"))
    for bad in QUOTED:
        rc, _, err = b.router("sync", TUNNELS=f"@@@ wg_dengar dengar.r1\n{bad}")
        assert rc == 1 and "a ' in a setting or its header line" in err, err
        assert (b.show("network"), b.show("firewall")) == before


def test_wrt_ctl_checks_quotes_as_the_router_does():
    import sys
    sys.path.insert(0, str(REPO))
    from wgt.wrt.core import config_problem
    assert config_problem(HOST_CONF) == ""
    for bad in QUOTED:
        assert config_problem(bad) == "a ' in a setting or its header line (the router's uci can't take that)"


# --- M13: a tunnel is known by its key ---

def test_names_gives_each_tunnel_its_key_fingerprint(tmp_path):
    import sys
    sys.path.insert(0, str(REPO))
    from wgt.wrt import fingerprint
    b = fresh_router(tmp_path)
    b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}")
    conf = tmp_path / "c.conf"
    conf.write_text(CONF)
    _, out, _ = b.router("names")
    assert out.strip() == f"wg_dengar_wp {fingerprint(str(conf))} wrt: dengar.warp.r1"


def test_dropping_the_tunnel_in_use_warns(tmp_path):
    b = fresh_router(tmp_path)
    b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}")
    b.wrt("use", "wg_dengar_wp")
    rc, _, err = b.router("sync", TUNNELS="")
    assert rc == 0 and "WARN: wg_dengar_wp was the tunnel in use" in err
    assert b.file("etc/wrt/active") == "none\n"


# --- M14: one change at a time ---

@pytest.mark.skipif(not shutil.which("flock") and SHELL[0] != "busybox", reason="no flock here (BusyBox has one)")
def test_use_waits_while_another_change_holds_the_lock(tmp_path):
    import time
    b = router_with(tmp_path)
    lock = b.root / "var/run/wrt.lock"
    holder = subprocess.Popen([*SHELL, "-c", f'exec 9> "{lock}"; flock 9; sleep 2'])
    time.sleep(0.5)
    started = time.monotonic()
    rc, _, err = b.wrt("use", "wg_t1")
    holder.wait()
    assert rc == 0, err
    assert time.monotonic() - started >= 1.0


def test_removing_a_network_joined_through_the_routers_own_entry_turns_that_off(tmp_path):
    b = wifi_box(tmp_path)
    b.uci("add travelmate uplink", "set travelmate.@uplink[0].device=radio0", "set travelmate.@uplink[0].ssid=Cafe",
          "set travelmate.@uplink[0].enabled=1")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    assert b.get("travelmate.@uplink[0].enabled") == "1"
    rc, _, err = wifi(b, "remove", WIFI_SSID="Cafe")
    assert rc == 0 and b.get("travelmate.@uplink[0].enabled") == "0", err


def test_wifi_list_counts_a_network_joined_through_the_routers_own_entry_as_listed(tmp_path):
    b = wifi_box(tmp_path, connected_to="Bespin")
    b.uci("set network.wwan=interface", "set wireless.trm_uplink4=wifi-iface", "set wireless.trm_uplink4.device=radio0",
          "set wireless.trm_uplink4.mode=sta", "set wireless.trm_uplink4.ssid=Bespin",
          "set wireless.trm_uplink4.network=wwan", "add travelmate uplink", "set travelmate.@uplink[0].device=radio0",
          "set travelmate.@uplink[0].ssid=Bespin", "set travelmate.@uplink[0].enabled=1")
    wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    rc, out, err = wifi(b, "list")
    assert rc == 0, err
    assert "Bespin  (connected: the uplink)\n" in out and "not in the list" not in out


def test_a_network_marked_off_is_saved_never_joined_and_listed_so(tmp_path):
    """wifi.conf's ! lines: the station and Travelmate entry are saved, the entry off; wifi list
    says so; init's bootstrap (no uplink yet) skips it for the first network that's on."""
    b = wifi_box(tmp_path, connected_to="Bespin")
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\n!Cafe::")
    assert rc == 0 and "Wi-Fi 'Cafe': uplink 2, off (saved, never joined)" in err, err
    assert b.get("travelmate.owrt_up_2_radio0.ssid") == "Cafe"
    assert b.get("travelmate.owrt_up_2_radio0.enabled") == "0"
    assert b.get("travelmate.owrt_up_1_radio0.enabled") == "1"
    assert b.get("wireless.owrt_sta_2_radio0.ssid") == "Cafe"
    rc, out, err = wifi(b, "list")
    assert rc == 0 and "  Cafe  (off in the list: saved, never joined)\n" in out, out
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nCafe::")
    assert rc == 0 and b.get("travelmate.owrt_up_2_radio0.enabled") == "1", err
    lib = (OPENWRT / "openwrt-lib.sh").read_text()
    assert """first=$(printf '%s\\n' "${WIFI_LIST:-}" | grep -v '^[#!]' | grep . | head -n 1)""" in lib


def gave_up(b: Box, entry: str) -> None:
    """What Travelmate does after 3 failed joins in a row."""
    b.uci(f"set travelmate.{entry}.enabled=0")


def revive(b: Box):
    """The box's helper, as cron runs it."""
    path = b.root / "usr/local/sbin/owrt-wifi"
    b.write("tmp/owrt-wifi", rooted(path.read_text().replace(str(b.root), ""), b.root), 0o755)
    return b._run([*SHELL, str(b.root / "tmp/owrt-wifi")])


def test_a_network_travelmate_gave_up_on_comes_back_one_thats_off_doesnt(tmp_path):
    """fruit, 2026-12-16: five bad minutes of the hotel's Wi-Fi, 3 failed joins, and Travelmate
    had switched the network off for good: the box lived on its cable, and had nothing once
    that was pulled. The helper, from cron, switches what the list has on back on."""
    b = wifi_box(tmp_path)
    b.write("etc/crontabs/root", "0 3 * * * /root/other\n")
    assert wifi(b, "sync", WIFI_LIST="Marriott::\n!Cafe::")[0] == 0
    tab = b.file("etc/crontabs/root").replace(str(b.root), "")
    assert tab == "0 3 * * * /root/other\n*/10 * * * * /usr/local/sbin/owrt-wifi\n"
    assert wifi(b, "sync", WIFI_LIST="Marriott::\n!Cafe::")[0] == 0
    assert b.file("etc/crontabs/root").count("owrt-wifi") == 1
    gave_up(b, "owrt_up_1_radio0")
    rc, out, _ = wifi(b, "list")
    assert rc == 0 and "  Marriott\n" in out, out       # on in the list, whatever Travelmate thinks now
    rc, _, err = revive(b)
    assert rc == 0, err
    assert b.get("travelmate.owrt_up_1_radio0.enabled") == "1"
    assert b.get("travelmate.owrt_up_2_radio0.enabled") == "0"
    (b.root / "calls.log").write_text("")
    revive(b)
    assert not any("commit" in c for c in b.calls())     # nothing to do: nothing written
    assert wifi(b, "sync", WIFI_LIST="!Marriott::\nCafe::")[0] == 0
    revive(b)
    assert b.get("travelmate.owrt_up_1_radio0.enabled") == "0"


def test_the_routers_own_entry_comes_back_only_while_its_listed(tmp_path):
    """fruit's Marriott entry is the router's own (LuCI's): marked while the list uses it; off
    the list (removed, even after Travelmate gave up on it; a sync without it) it stays off.
    remove all takes the helper, its cron line and the marks away."""
    b = wifi_box(tmp_path)
    b.uci("add travelmate uplink", "set travelmate.@uplink[0].device=radio0", "set travelmate.@uplink[0].ssid=Marriott",
          "set travelmate.@uplink[0].enabled=0")
    both, one = "Bespin::correct-horse\nMarriott::", "Bespin::correct-horse"
    for leave in (lambda: wifi(b, "remove", WIFI_SSID="Marriott"), lambda: wifi(b, "sync", WIFI_LIST=one)):
        assert wifi(b, "sync", WIFI_LIST=both)[0] == 0
        gave_up(b, "@uplink[0]")
        revive(b)
        assert b.get("travelmate.@uplink[0].enabled") == "1"
        gave_up(b, "@uplink[0]")
        rc, _, err = leave()
        assert rc == 0, err
        revive(b)
        assert b.get("travelmate.@uplink[0].enabled") == "0"
    wifi(b, "sync", WIFI_LIST=both)
    rc, _, err = wifi(b, "remove", WIFI_SSID="all")
    assert rc == 0, err
    assert b.get("travelmate.@uplink[0].owrt_on") is None
    assert b.file("usr/local/sbin/owrt-wifi") is None and "owrt-wifi" not in (b.file("etc/crontabs/root") or "")
    assert b.file("lib/upgrade/keep.d/owrt-wifi") is None


def test_use_says_when_it_runs_without_its_lock(tmp_path):
    """L2 (review 1795897640): with no flock, use still works but says it has no lock; with
    one (BusyBox's applet), it says nothing about it."""
    b = router_with(tmp_path)
    rc, _, err = b.wrt("use", "wg_t1")
    assert rc == 0, err
    has_flock = bool(shutil.which("flock")) or SHELL[0] == "busybox"
    assert ("no flock here" in err) == (not has_flock)


# --- https on|off: the web page (uhttpd.main, the router's own, only when asked) ---

def web_router(tmp_path: Path, tls: bool = True) -> Box:
    """A router with LuCI's web server as OpenWrt 25.12 ships it: HTTP and HTTPS both listening,
    HTTP not sent to HTTPS; a TLS library for uhttpd (unless tls=False)."""
    b = fresh_router(tmp_path)
    b.write("etc/init.d/uhttpd", INIT_STUB, 0o755)
    b.uci("set network.lan.ipaddr=10.11.12.13/24", "set uhttpd.main=uhttpd",
          "add_list uhttpd.main.listen_http=0.0.0.0:80", "add_list uhttpd.main.listen_http=[::]:80",
          "add_list uhttpd.main.listen_https=0.0.0.0:443", "add_list uhttpd.main.listen_https=[::]:443",
          "set uhttpd.main.redirect_https=0", "set uhttpd.main.cert=/etc/uhttpd.crt",
          "set uhttpd.main.key=/etc/uhttpd.key")
    b.write("etc/uhttpd.crt", "cert")
    if tls:
        b.write("usr/lib/libustream-ssl.so", "")
    return b


def https(b: Box, step: str):
    # A path as on the box: the harness roots it (a test's own tmp path would be rooted twice
    # where that is under /tmp, as on Linux).
    return b.router(f"https-{step}", USTREAM_SSL="/usr/lib/libustream-ssl.so")


INIT_STUB = """#!/bin/sh
echo "init.d/$(basename "$0") $*" >> "$OWRT_ROOT/calls.log"
"""


def test_https_show_says_on_not_forced_as_openwrt_ships_it(tmp_path):
    b = web_router(tmp_path)
    rc, out, err = https(b, "show")
    assert rc == 0, err
    assert out.startswith("https: on, not forced (both http://10.11.12.13/ and https://10.11.12.13/")
    assert "init.d/uhttpd restart" not in b.calls()


def test_https_off_is_plain_http_only_and_restarts_uhttpd(tmp_path):
    b = web_router(tmp_path)
    rc, _, err = https(b, "off")
    assert rc == 0, err
    assert b.get("uhttpd.main.listen_https") is None and b.get("uhttpd.main.redirect_https") == "0"
    assert b.get("uhttpd.main.listen_http") == "0.0.0.0:80 [::]:80"             # untouched
    assert "init.d/uhttpd restart" in b.calls() and "http://10.11.12.13/" in err
    assert https(b, "show")[1] == "https: off (plain HTTP only: http://10.11.12.13/)\n"
    rc, _, err = https(b, "off")                                                # again: nothing to delete
    assert rc == 0, err


def test_https_on_listens_on_443_and_sends_http_there(tmp_path):
    b = web_router(tmp_path)
    https(b, "off")
    rc, _, err = https(b, "on")
    assert rc == 0, err
    assert b.get("uhttpd.main.listen_https") == "0.0.0.0:443 [::]:443"
    assert b.get("uhttpd.main.redirect_https") == "1"
    assert https(b, "show")[1].startswith("https: on (https://10.11.12.13/; plain HTTP is sent there)")
    https(b, "on")                                                             # again: the same
    assert b.get("uhttpd.main.listen_https") == "0.0.0.0:443 [::]:443"


def test_https_on_without_a_tls_library_changes_nothing(tmp_path):
    b = web_router(tmp_path, tls=False)
    https(b, "off")
    before = b.show("uhttpd")
    rc, _, err = https(b, "on")
    assert rc == 1 and "install luci-ssl" in err
    assert b.show("uhttpd") == before


def test_https_without_luci_says_so(tmp_path):
    b = fresh_router(tmp_path)
    for step in ("show", "on", "off"):
        rc, _, err = https(b, step)
        assert rc == 1 and "LuCI isn't installed" in err, err


def test_the_helpers_status_says_the_web_pages_https(tmp_path):
    """The installed helper reports owrt_https_state (openwrt-lib.sh's, put in by helper_text)."""
    b = web_router(tmp_path)
    b.install_helper()
    assert "HTTPS=both" in b.wrt("status")[1]
    https(b, "off")
    assert "HTTPS=off" in b.wrt("status")[1]
    https(b, "on")
    assert "HTTPS=on" in b.wrt("status")[1]
    assert "HTTPS=none" in router_with(tmp_path / "bare").wrt("status")[1]


def test_the_helpers_status_says_travelmates_wifi_uplink(tmp_path):
    """The installed helper reports owrt_wifi_state (openwrt-lib.sh's, put in by helper_text):
    the network Travelmate is on and its status, from its runtime file (2.4's place, or the
    one trm_rtfile names); nothing when there's none."""
    b = web_router(tmp_path)
    b.install_helper()
    out = b.wrt("status")[1]
    assert "TRM_SSID=\n" in out and "TRM_STATE=\n" in out
    rt = '{"data": {"travelmate_status": "%s", "station_id": "radio0/%s/-"}}'
    b.write("var/run/travelmate/travelmate.runtime.json", rt % ("connected, net ok/58", "Hotel/Guest"))
    out = b.wrt("status")[1]
    assert "TRM_SSID=Hotel/Guest\n" in out and "TRM_STATE=connected, net ok/58\n" in out
    b.write("var/run/travelmate/travelmate.runtime.json", rt % ("running, not connected", "Hotel"))
    out = b.wrt("status")[1]
    assert "TRM_SSID=\n" in out and "TRM_STATE=running, not connected\n" in out
    b.write("tmp/elsewhere.json", rt % ("connected, net cp/12", "Inn"))
    b.uci("set travelmate.global=travelmate", f"set travelmate.global.trm_rtfile={b.root}/tmp/elsewhere.json")
    assert "TRM_SSID=Inn\n" in b.wrt("status")[1]


def port_router(tmp_path: Path) -> Box:
    """A one-port router (its port eth0 in br-lan) with the box's port helper, as either tool
    installs it (/usr/local/sbin/owrt-port)."""
    b = fresh_router(tmp_path)
    b.uci("add network device", "set network.@device[0].name=br-lan", "add_list network.@device[0].ports=eth0")
    b.write("usr/local/sbin/owrt-port", rooted((OPENWRT / "owrt-port").read_text(), b.root), 0o755)
    return b


def test_the_port_is_the_boxs_moved_by_routers_step_and_kept_by_undo(tmp_path):
    """router.sh port (wrt-ctl port) runs the box's owrt-port: the one port out of the LAN as
    the uplink owrt_wan, in the wan zone; the helper's status says so; undo leaves the port as
    it's set (and its helper), and takes the helper only once the port is back and no other
    tool is on the box."""
    b = port_router(tmp_path)
    assert b.router("port")[1] == "PORT=lan\nPRIORITY=low\n"
    rc, _, err = b.router("port", "wan")
    assert rc == 0, err
    assert b.get("network.owrt_wan.device") == "eth0" and b.get("network.owrt_wan.proto") == "dhcp"
    assert "eth0" not in (b.get("network.@device[0].ports") or "")
    assert "owrt_wan" in b.get("firewall.@zone[1].network")
    assert b.file("etc/owrt/port-lan") is not None
    assert b.router("port")[1] == "PORT=wan\nPRIORITY=low\n"
    b.install_helper()
    assert "PORT=wan" in b.wrt("status")[1]
    rc, _, err = b.router("undo")
    assert rc == 0 and "kept: the ethernet port" in err, err
    assert (b.root / "usr/local/sbin/owrt-port").exists()
    rc, _, err = b.router("port", "lan")
    assert rc == 0, err
    assert b.get("network.owrt_wan") is None and "eth0" in b.get("network.@device[0].ports")
    b.write("usr/local/sbin/tunnel-puck-exit", "", 0o755)          # tunnel-puck's still here
    b.router("undo")
    assert (b.root / "usr/local/sbin/owrt-port").exists()
    (b.root / "usr/local/sbin/tunnel-puck-exit").unlink()
    b.router("undo")
    assert not (b.root / "usr/local/sbin/owrt-port").exists()


def test_the_ports_priority_puts_it_behind_or_ahead_of_wifi_and_never_ties(tmp_path):
    """port priority: low (the default) behind every Wi-Fi uplink (metric 1000: none set is 0,
    Travelmate's own 100, the tools' 600), high ahead (10). Kept on the box, so it holds when
    the port becomes the uplink later, and changes the route at once while it is. port wan
    again puts the priority's metric back on a port set up before (100, which tied
    Travelmate's Wi-Fi), and changes nothing once it's there."""
    b = port_router(tmp_path)
    b.uci("set network.tmate_wwan=interface", "set network.tmate_wwan.metric=100",
          "add_list firewall.@zone[1].network=tmate_wwan")
    rc, _, err = b.router("port", "wan")
    assert rc == 0 and "behind Wi-Fi (priority low" in err, err
    assert b.get("network.owrt_wan.metric") == "1000"
    rc, out, _ = b.router("port", "priority")
    assert out == "PRIORITY=low\n"
    rc, _, err = b.router("port", "priority", "high")
    assert rc == 0 and "WARN" not in err, err
    assert b.get("network.owrt_wan.metric") == "10" and b.file("etc/owrt/port-priority") == "high\n"
    assert b.router("port")[1] == "PORT=wan\nPRIORITY=high\n"
    b.uci("set network.owrt_wan.metric=100")
    rc, _, err = b.router("port", "wan")
    assert rc == 0 and "priority (high) is back" in err, err
    assert b.get("network.owrt_wan.metric") == "10"
    rc, _, err = b.router("port", "wan")
    assert rc == 0 and "the uplink already" in err and "back" not in err, err
    rc, _, err = b.router("port", "priority", "low")
    assert rc == 0 and b.get("network.owrt_wan.metric") == "1000" and b.file("etc/owrt/port-priority") is None
    assert b.router("port", "priority", "middle")[0] == 2


def test_a_high_priority_port_warns_of_a_wifi_uplink_it_cant_be_ahead_of(tmp_path):
    """A Wi-Fi uplink with no metric (0) or one at most 10 can't be outranked: high says so,
    and is still kept. Set before the port is the uplink, it's what port wan uses."""
    b = port_router(tmp_path)
    b.uci("set network.tmate_wwan=interface", "add_list firewall.@zone[1].network=tmate_wwan")
    rc, _, err = b.router("port", "priority", "high")
    assert rc == 0 and "WARN: the port can't be ahead of tmate_wwan(0)" in err, err
    b.router("port", "wan")
    assert b.get("network.owrt_wan.metric") == "10"


def test_a_two_port_routers_wan_port_keeps_the_routers_own_priority(tmp_path):
    """Its own wan network, the router's: priority is a one-port box's, and refused here
    (shown with the wan port as a LAN port: the harness can't fake /sys for one in place)."""
    b = port_router(tmp_path)
    b.uci("set network.wan=interface", "set network.wan.device=eth1")
    b.write("etc/owrt/wan-port", "br-lan eth1 - -\n")          # its wan port a LAN port (port lan)
    rc, _, err = b.router("port", "priority", "high")
    assert rc == 1 and "keeps the router's own priority" in err, err
    assert b.file("etc/owrt/port-priority") is None
    assert b.router("port")[1] == "PORT=wanlan\nWANPORT=eth1\n"


def test_the_one_port_isnt_put_back_in_the_lan_while_its_the_uplink(tmp_path):
    """A one-port box: port lan refused while its port is the uplink (as a two-port box's
    wan port is), the settings untouched; once Wi-Fi is the uplink, it goes back."""
    b = port_router(tmp_path)
    b.router("port", "wan")
    b.state(route="default via 192.168.1.1 dev eth0\n")
    rc, _, err = b.router("port", "lan")
    assert rc != 0 and "the uplink right now" in err, err
    assert b.get("network.owrt_wan.device") == "eth0"
    b.state(route="default via 192.168.3.1 dev phy0-sta0\n")
    rc, _, err = b.router("port", "lan")
    assert rc == 0, err
    assert b.get("network.owrt_wan") is None


def test_check_says_where_the_port_is(tmp_path):
    b = port_router(tmp_path)
    b.write("etc/openwrt_release", "DISTRIB_RELEASE='25.12.6'\nDISTRIB_TARGET='ramips/mt76x8'\n")
    assert "INFO  the ethernet port is in the LAN (port wan makes it the uplink)" in b.router("check")[1]
    b.router("port", "wan")
    assert "INFO  the ethernet port is the uplink (port lan puts it back in the LAN)" in b.router("check")[1]


def test_the_boxs_lan_address_is_shown_set_and_kept_clear_of_its_uplink(tmp_path):
    """router.sh box-lan (both tools' lan): LAN= as uci has it (an old-style netmask read as
    its bits); a new address set as <address/bits>, netmask dropped, WAS= the old; the same
    address again changes nothing; one overlapping the uplink's network refused, uci untouched."""
    b = fresh_router(tmp_path)
    b.uci("set network.lan.ipaddr=10.10.10.10", "set network.lan.netmask=255.255.255.0")
    b.state(**{"addr/phy0-sta0": "192.168.3.2/24"})
    assert b.router("box-lan")[1] == "LAN=10.10.10.10/24\n"
    rc, out, err = b.router("box-lan", "192.168.100.1/24")
    assert rc == 0, err
    assert out == "LAN=192.168.100.1/24\nWAS=10.10.10.10/24\n" and "moves from 10.10.10.10/24" in err
    assert b.get("network.lan.ipaddr") == "192.168.100.1/24" and b.get("network.lan.netmask") is None
    rc, out, err = b.router("box-lan", "192.168.100.1/24")
    assert rc == 0 and "already" in err and "WAS=192.168.100.1/24" in out
    rc, _, err = b.router("box-lan", "192.168.3.1/24")
    assert rc != 0 and "overlaps the uplink's network (192.168.3.2/24 on phy0-sta0)" in err, err
    assert b.get("network.lan.ipaddr") == "192.168.100.1/24"
    # Addresses past 2^31 apart (BusyBox awk's %d stops there, and every range looked the same).
    b.state(**{"addr/phy0-sta0": "172.20.9.89/20"})
    rc, out, err = b.router("box-lan", "192.168.102.1/24")
    assert rc == 0 and "WAS=192.168.100.1/24" in out, err


def test_a_pucks_box_lan_is_openwrts_only(tmp_path):
    """puck.sh box-lan runs the same owrt_lan on OpenWrt; a Pi has no LAN of its own."""
    lib = (TPK / "puck-debian.sh").read_text()
    assert 'target_box_lan() { die "a Pi puck has no LAN of its own' in lib
    assert "target_box_lan() { owrt_lan" in (TPK / "puck-openwrt.sh").read_text()


def test_init_names_the_box_as_the_tools_store_it(tmp_path):
    """init sets the hostname (LuCI's header) to the box's folder name, every time: a name set
    by hand (a nickname) is put back; one that isn't a-z, 0-9 and - is refused."""
    b = fresh_router(tmp_path)
    b.uci("add system system", "set system.@system[0].hostname=mcnug")
    rc, _, err = b.router("init", DEVICE="mcnugget")
    assert rc == 0, err
    assert b.get("system.@system[0].hostname") == "mcnugget" and "hostname: mcnugget" in err
    assert "init.d/system reload" in b.calls()
    rc, _, err = b.router("init", DEVICE="Mc_Nugget")
    assert rc != 0 and "a-z, 0-9 and - only" in err
    assert b.get("system.@system[0].hostname") == "mcnugget"


def test_a_puck_names_itself_at_init_from_its_folder_not_puck_name():
    assert 'owrt_hostname "$1"' in (TPK / "puck-openwrt.sh").read_text()
    assert 'init) target_init "${1:-}"' in (TPK / "puck.sh").read_text()


# --- a tunnel left on another uplink comes back to the best one (owrt-port endpoints) ---

PINNED = "66.234.152.98 via 192.168.100.1 dev eth0.1 proto static metric 1000\n"


def two_uplinks(tmp_path: Path, wifi_up: bool = True, route: str = PINNED) -> Box:
    """fruit's case: the cable (owrt_wan, eth0.1, priority low: 1000, to a box without
    internet) and Wi-Fi (wwan, phy0-sta0, 600), both in the wan zone; the tunnel wg_proton up,
    its server's route netifd made through <route>."""
    b = port_router(tmp_path)
    b.uci("add_list firewall.@zone[1].network=owrt_wan", "add_list firewall.@zone[1].network=wwan")
    default = '"route": [{"target": "0.0.0.0", "mask": 0, "nexthop": "%s"}]'
    b.state(l3_owrt_wan="eth0.1", l3_wwan="phy0-sta0", hostroutes=route,
            ep_wg_proton="pubkey-proton\t66.234.152.98:51820\n", ep_pucknet="pubkey-nug\t192.168.100.1:52100\n")
    b.write("state/status/owrt_wan", "{%s, \"metric\": 1000}" % (default % "192.168.100.1"))
    b.write("state/status/wwan", "{%s, \"metric\": 600}" % (default % "172.20.0.1"))
    b.up("owrt_wan", "wg_proton", "pucknet", *(["wwan"] if wifi_up else []))
    return b


def wait_for(done) -> None:
    """Until what the hook runs detached is done: a minute at most (a loaded machine is slow)."""
    end = time.monotonic() + 60
    while not done() and time.monotonic() < end:
        time.sleep(0.1)


def endpoints(b: Box):
    return b._run([*SHELL, str(b.root / "usr/local/sbin/owrt-port"), "endpoints"])


def test_a_tunnel_left_on_the_cable_comes_back_to_wifi(tmp_path):
    """It came up while Wi-Fi was off: netifd routed its server through the cable and kept
    that route (it stays when the tunnel goes down too). Wi-Fi back: down, the route taken
    away, up again (netifd then routes it through Wi-Fi). pucknet's peers are left alone."""
    b = two_uplinks(tmp_path)
    b.state(hostroutes=PINNED + "192.168.100.1 dev eth0.1 proto static metric 1000\n")
    rc, _, err = endpoints(b)
    assert rc == 0, err
    assert "wg_proton: its server (66.234.152.98) is routed through eth0.1" in err and "through phy0-sta0" in err
    calls = b.calls()
    down = calls.index("ubus call network.interface.wg_proton down")
    gone = calls.index("ip -4 route del 66.234.152.98 via 192.168.100.1 dev eth0.1")
    assert down < gone < calls.index("ubus call network.interface.wg_proton up")
    assert b.is_up("wg_proton")
    assert b.file("state/hostroutes") == "192.168.100.1 dev eth0.1 proto static metric 1000\n"
    assert not any("pucknet" in c and ("down" in c or "route del" in c) for c in calls)


def test_a_tunnel_already_on_the_best_uplink_or_with_no_route_is_left_alone(tmp_path):
    for case in ("on wifi", "no route", "wifi down"):
        b = two_uplinks(tmp_path / case.replace(" ", "-"), wifi_up=case != "wifi down",
                        route={"on wifi": "66.234.152.98 via 172.20.0.1 dev phy0-sta0 proto static metric 600\n",
                               "no route": ""}.get(case, PINNED))
        rc, _, err = endpoints(b)
        assert rc == 0, (case, err)
        assert not any("wg_proton down" in c or "route del" in c for c in b.calls()), case


def test_the_best_uplink_is_the_lowest_metric_with_a_default_route(tmp_path):
    """The port at priority high (10) is ahead of Wi-Fi: a tunnel on Wi-Fi moves to the cable.
    An uplink up without a default route (no DHCP answer yet) isn't a way out."""
    b = two_uplinks(tmp_path, route="66.234.152.98 via 172.20.0.1 dev phy0-sta0 proto static metric 600\n")
    b.state(status_owrt_wan='{"route": [], "metric": 10}')
    endpoints(b)
    assert "ubus call network.interface.wg_proton down" not in b.calls()
    b.state(status_owrt_wan='{"route": [{"target": "0.0.0.0", "nexthop": "192.168.100.1"}], "metric": 10}')
    endpoints(b)
    assert "ip -4 route del 66.234.152.98 via 172.20.0.1 dev phy0-sta0" in b.calls()


def test_the_hook_runs_it_when_an_uplink_comes_up_and_goes_with_the_helper(tmp_path):
    """Placed with the port's switch by either tool, kept in backups; an uplink up runs
    endpoints, detached; pucknet or the LAN coming up doesn't, nor a tunnel but for itself;
    undo takes it with the helper."""
    b = two_uplinks(tmp_path)
    rc, _, err = b.router("sync", TUNNELS="")
    assert rc == 0, err
    b.write("usr/local/sbin/owrt-port", rooted((OPENWRT / "owrt-port").read_text(), b.root), 0o755)
    hook = b.root / "etc/hotplug.d/iface/92-owrt-uplinks"
    assert "/etc/hotplug.d/iface/92-owrt-uplinks" in b.file("lib/upgrade/keep.d/owrt")
    b.uci("set network.wgpk_dengar=interface", "set network.wgpk_dengar.proto=wireguard")
    for i in ("pucknet", "lan", "wgpk_dengar"):
        b._run([*SHELL, str(hook)], extra={"ACTION": "ifup", "INTERFACE": i})
    time.sleep(0.5)
    b._run([*SHELL, str(hook)], extra={"ACTION": "ifdown", "INTERFACE": "wwan"})
    assert "ubus call network.interface.wg_proton down" not in b.calls()
    b._run([*SHELL, str(hook)], extra={"ACTION": "ifup", "INTERFACE": "wwan"})
    wait_for(lambda: b.file("state/hostroutes") == "")
    assert b.file("state/hostroutes") == ""
    b.router("undo")
    assert not hook.exists()


def test_a_tunnel_that_comes_up_after_the_uplinks_check_is_moved_too(tmp_path):
    """fruit, 2026-12-17: Wi-Fi came back, its check moved Proton, and the dengar link, still
    starting then, came up 3 s later onto the cable's old route. Its own ifup moves it, and
    only it."""
    b = two_uplinks(tmp_path)
    b.state(hostroutes=PINNED + PINNED.replace("66.234.152.98", "192.3.63.161"),
            ep_wgpk_dengar="pubkey-dengar\t192.3.63.161:51821\n")
    b.up("wgpk_dengar")
    b.uci("set network.wgpk_dengar=interface", "set network.wgpk_dengar.proto=wireguard")
    assert b.router("sync", TUNNELS="")[0] == 0
    b.write("usr/local/sbin/owrt-port", rooted((OPENWRT / "owrt-port").read_text(), b.root), 0o755)
    b._run([*SHELL, str(b.root / "etc/hotplug.d/iface/92-owrt-uplinks")],
           extra={"ACTION": "ifup", "INTERFACE": "wgpk_dengar"})
    wait_for(lambda: "ubus call network.interface.wgpk_dengar up" in b.calls())
    assert b.file("state/hostroutes") == PINNED and b.is_up("wgpk_dengar")
    assert "ubus call network.interface.wg_proton down" not in b.calls()


def test_a_tunnel_that_keeps_coming_up_on_the_wrong_uplink_isnt_restarted_forever(tmp_path):
    """Its restart runs the hook again: three in a row, then it's left, said, until an uplink
    comes up; one that's on the best uplink starts the count afresh."""
    b = two_uplinks(tmp_path)

    def tunnel_up() -> str:
        b.state(hostroutes=PINNED)                       # netifd picked the cable again
        rc, _, err = b._run([*SHELL, str(b.root / "usr/local/sbin/owrt-port"), "endpoints", "wg_proton"])
        assert rc == 0, err
        return err

    def downs() -> int:
        return b.calls().count("ubus call network.interface.wg_proton down")
    said = [tunnel_up() for _ in range(5)]
    assert downs() == 3 and "left as it is" in said[3] and "left as it is" in said[4]
    b.state(hostroutes=PINNED)
    endpoints(b)                                         # an uplink up
    assert downs() == 4
    b.state(hostroutes="66.234.152.98 via 172.20.0.1 dev phy0-sta0 proto static metric 600\n")
    b._run([*SHELL, str(b.root / "usr/local/sbin/owrt-port"), "endpoints", "wg_proton"])
    for _ in range(5):
        tunnel_up()
    assert downs() == 7


# --- the box's own settings (owrt_settings: init and settings, from router.conf) ---

def test_settings_set_the_web_page_and_travelmates_scanning_once(tmp_path):
    """HTTPS and TRAVELMATE_PROACTIVE as router.conf says, changed only when they differ."""
    b = web_router(tmp_path)
    b.uci("set travelmate.global=travelmate", "set travelmate.global.trm_proactive=1")
    rc, _, err = b.router("settings", BOX_HTTPS="off", BOX_PROACTIVE="off")
    assert rc == 0, err
    assert b.get("uhttpd.main.listen_https") is None and b.get("uhttpd.main.redirect_https") == "0"
    assert b.get("travelmate.global.trm_proactive") == "0" and "proactive scanning off" in err
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router("settings", BOX_HTTPS="off", BOX_PROACTIVE="off")
    assert rc == 0 and "https: off" in err and "proactive scanning: off" in err, err
    assert "init.d/uhttpd" not in " ".join(b.calls())
    rc, _, err = b.router("settings")                   # none sent: each left as it is
    assert rc == 0 and err == "", err


def test_settings_keep_one_cron_line_for_the_wireguard_watchdog(tmp_path):
    """WG_WATCHDOG: the one cron line for OpenWrt's wireguard_watchdog, every N minutes (a
    hand-made every-minute one replaced), or none (off); the crontab's other lines stay."""
    b = fresh_router(tmp_path)
    b.write("etc/init.d/cron", INIT_STUB, 0o755)
    b.write("usr/bin/wireguard_watchdog", "#!/bin/sh\n", 0o755)
    b.write("etc/crontabs/root", "* * * * * wireguard_watchdog\n0 3 * * * /root/other\n")

    def tab():
        return b.file("etc/crontabs/root").replace(str(b.root), "")
    rc, _, err = b.router("settings", BOX_WG_WATCHDOG="5")
    assert rc == 0 and "every 5 min (cron)" in err, err
    assert tab() == "0 3 * * * /root/other\n*/5 * * * * /usr/bin/wireguard_watchdog\n"
    assert "init.d/cron restart" in b.calls()
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router("settings", BOX_WG_WATCHDOG="5")
    assert rc == 0 and "init.d/cron restart" not in b.calls(), err
    b.router("settings", BOX_WG_WATCHDOG="60")
    assert tab() == "0 3 * * * /root/other\n0 * * * * /usr/bin/wireguard_watchdog\n"
    rc, _, err = b.router("settings", BOX_WG_WATCHDOG="off")
    assert rc == 0 and tab() == "0 3 * * * /root/other\n" and "off" in err
    (b.root / "usr/bin/wireguard_watchdog").unlink()
    rc, _, err = b.router("settings", BOX_WG_WATCHDOG="5")
    assert rc == 0 and "isn't here" in err and tab() == "0 3 * * * /root/other\n"


def log_router(tmp_path: Path, free: str = "632") -> Box:
    b = fresh_router(tmp_path)
    for name in ("log", "cron"):
        b.write(f"etc/init.d/{name}", INIT_STUB, 0o755)
    b.uci("add system system", "set system.@system[0].log_size=64")
    b.state(**{"df-free": free, "logread": "Dec 12 05:08 before\n"})
    return b


def test_the_log_kept_on_flash_is_capped_and_comes_back_off(tmp_path):
    """LOG_KB: logd's file on flash (the memory buffer stays its size), at most that much in
    its two halves, never over a quarter of the free flash; cron's per-job lines left out.
    off: memory only again, the file deleted. A router's own log file is left alone."""
    b = log_router(tmp_path)
    s = "system.@system[0]"
    rc, _, err = b.router("settings", BOX_LOG_KB="128")
    assert rc == 0, err
    assert b.get(f"{s}.log_file").endswith("/etc/owrt/log/messages")
    assert (b.get(f"{s}.log_size"), b.get(f"{s}.log_buffer_size"), b.get(f"{s}.cronloglevel")) == ("64", "64", "9")
    assert b.file("etc/owrt/log/messages") == "Dec 12 05:08 before\n"       # what memory had, first
    assert "init.d/log restart" in b.calls() and "128 KB at most" in err
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router("settings", BOX_LOG_KB="128")
    assert rc == 0 and "kept on flash" in err and "init.d/log restart" not in b.calls(), err
    rc, _, err = b.router("settings", BOX_LOG_KB="4096")               # (632 free + 1) / 4
    assert rc == 0 and "158 kept: a quarter of the free flash" in err, err
    assert b.get(f"{s}.log_size") == "79" and b.get(f"{s}.log_buffer_size") == "64"
    b.state(**{"df-free": "20"})
    rc, _, err = b.router("settings", BOX_LOG_KB="128")
    assert rc == 0 and "too little free flash" in err and b.get(f"{s}.log_size") == "79", err
    rc, out, err = b.router("log-show")
    assert rc == 0 and out == "Dec 12 05:08 before\n"
    b.write("etc/owrt/log/messages.old", "older\n")
    assert b.router("log-show")[1] == "older\nDec 12 05:08 before\n"
    rc, _, err = b.router("settings", BOX_LOG_KB="off")
    assert rc == 0 and "memory only again" in err, err
    assert b.get(f"{s}.log_file") is None and b.get(f"{s}.log_buffer_size") is None
    assert b.get(f"{s}.log_size") == "64" and b.get(f"{s}.cronloglevel") is None
    assert b.file("etc/owrt/log/messages") is None and b.file("etc/owrt/log/messages.old") is None
    b.state(logread="from memory\n")
    assert b.router("log-show")[1] == "from memory\n"
    b.uci(f"set {s}.log_file=/root/mine")
    rc, _, err = b.router("settings", BOX_LOG_KB="128")
    assert rc == 0 and "its own log file (/root/mine)" in err and b.get(f"{s}.log_size") == "64"


def test_init_sets_the_box_settings_too():
    assert "    owrt_settings\n" in (OPENWRT / "router.sh").read_text().split("do_init() {", 1)[1].split("\n}\n", 1)[0]


# --- wifi edit's two steps: wifi-export (what the box has), wifi-sync WIFI_EXACT=1 (exactly the list) ---

def fruit_like(tmp_path: Path) -> Box:
    """fruitsalad-tm as it was: the router's own stations and Travelmate entries (Bespin,
    Ritz off, Marriott: the uplink now), none of the box's."""
    b = wifi_box(tmp_path, connected_to="Marriott")
    (b.root / "etc/init.d/travelmate").chmod(0o755)
    b.uci("set network.wwan=interface")
    for n, (ssid, key, on) in enumerate((("Bespin", "correct-horse", "1"), ("Ritz", "hotel-pass", "0"),
                                         ("Marriott", "", "1")), 4):
        b.uci(f"set wireless.trm_uplink{n}=wifi-iface", f"set wireless.trm_uplink{n}.device=radio0",
              f"set wireless.trm_uplink{n}.mode=sta", f"set wireless.trm_uplink{n}.ssid={ssid}",
              f"set wireless.trm_uplink{n}.network=wwan",
              f"set wireless.trm_uplink{n}.disabled={'0' if ssid == 'Marriott' else '1'}",
              f"set wireless.trm_uplink{n}.encryption={'psk2' if key else 'none'}",
              "add travelmate uplink", f"set travelmate.@uplink[{n - 4}].device=radio0",
              f"set travelmate.@uplink[{n - 4}].ssid={ssid}", f"set travelmate.@uplink[{n - 4}].enabled={on}")
        if key:
            b.uci(f"set wireless.trm_uplink{n}.key={key}")
    return b


def test_wifi_export_gives_every_network_with_its_state_and_password(tmp_path):
    b = fruit_like(tmp_path)
    rc, out, err = wifi(b, "export")
    assert rc == 0, err
    assert out == ("WIFI\t1\t0\tBespin::correct-horse\nWIFI\t0\t0\tRitz::hotel-pass\n"
                   "WIFI\t1\t1\tMarriott::\n")


def test_wifi_export_names_what_an_exact_sync_deletes_that_isnt_a_network(tmp_path):
    """A router's own Travelmate entry with no station isn't a network wifi edit can show (no
    password): export says GONE, since an exact sync deletes it. A station of the router's own
    no entry names is a network (its key, on or off), offered like any: kept or not."""
    b = fruit_like(tmp_path)
    b.uci("add travelmate uplink", "set travelmate.@uplink[3].device=radio0", "set travelmate.@uplink[3].ssid=Lounge",
          "set travelmate.@uplink[3].enabled=1",
          "set wireless.cafe=wifi-iface", "set wireless.cafe.device=radio0", "set wireless.cafe.mode=sta",
          "set wireless.cafe.ssid=Cafe", "set wireless.cafe.network=wwan", "set wireless.cafe.disabled=1")
    rc, out, err = wifi(b, "export")
    assert rc == 0, err
    gone = [line for line in out.splitlines() if line.startswith("GONE\t")]
    assert gone == ["GONE\tTravelmate's own entry for 'Lounge' (radio0, no saved station)"], out
    assert "WIFI\t0\t0\tCafe::" in out.splitlines(), out
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nMarriott::", WIFI_EXACT="1")
    assert rc == 0, err
    assert b.get("wireless.cafe") is None
    rc, out, err = wifi(b, "export")
    assert "GONE" not in out and "Lounge" not in out, out


def test_an_ssid_with_a_backslash_that_is_the_uplink_is_kept_and_offered(tmp_path):
    """awk -v takes backslash escapes: an uplink on "Joe\\Net" never matched iwinfo's line,
    so export called it gone and an exact sync deleted it, the remote box's way in."""
    b = wifi_box(tmp_path, connected_to="Joe\\Net")
    (b.root / "etc/init.d/travelmate").chmod(0o755)
    b.uci("set network.wwan=interface", "set wireless.joe=wifi-iface", "set wireless.joe.device=radio0",
          "set wireless.joe.mode=sta", "set wireless.joe.ssid='Joe\\Net'", "set wireless.joe.network=wwan",
          "set wireless.joe.encryption=psk2", "set wireless.joe.key=joes-password")
    rc, out, err = wifi(b, "export")
    assert rc == 0, err
    assert "WIFI\t1\t1\tJoe\\Net::joes-password" in out.splitlines() and "GONE" not in out, out
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse", WIFI_EXACT="1")
    assert rc == 0, err
    assert b.get("wireless.joe.ssid") == "Joe\\Net" and "kept, it's the uplink right now" in err


def test_a_network_marked_off_while_its_the_uplink_is_left_on(tmp_path):
    """wifi off <uplink> (a ! line): its station and entry were made off at once, and the
    remote box dropped off its only uplink. Left on, said; off at a sync once it isn't."""
    b = wifi_box(tmp_path, connected_to="Bespin")
    (b.root / "etc/init.d/travelmate").chmod(0o755)
    b.uci("set network.wwan=interface")
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse")
    assert rc == 0, err
    rc, _, err = wifi(b, "sync", WIFI_LIST="!Bespin::correct-horse")
    assert rc == 0, err
    assert "marked off, but it's the router's uplink right now: left on" in err
    assert {b.get(f"travelmate.owrt_up_1_{r}.enabled") for r in ("radio0", "radio1")} == {"1"}
    b.state(iwinfo="", route="default via 192.168.1.1 dev eth0\n")          # off it now
    rc, _, err = wifi(b, "sync", WIFI_LIST="!Bespin::correct-horse")
    assert rc == 0 and "left on" not in err, err
    assert {b.get(f"travelmate.owrt_up_1_{r}.enabled") for r in ("radio0", "radio1")} == {"0"}


def test_an_exact_sync_deletes_every_one_of_many_router_entries(tmp_path):
    """The router's own entries go as @uplink[i], highest first: a text sort put [10] below
    [1], and after the deletes shifted the numbers, [10] and [11] were left behind."""
    b = wifi_box(tmp_path)
    (b.root / "etc/init.d/travelmate").chmod(0o755)
    b.uci("set network.wwan=interface")
    for i in range(12):
        b.uci("add travelmate uplink", f"set travelmate.@uplink[{i}].device=radio0",
              f"set travelmate.@uplink[{i}].ssid=Net{i}", f"set travelmate.@uplink[{i}].enabled=1")
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse", WIFI_EXACT="1")
    assert rc == 0, err
    left = [x.get("ssid") for x in b.committed("travelmate") if x["type"] == "uplink" and x["anon"]]
    assert left == [], left


def test_an_exact_sync_leaves_the_box_exactly_the_list(tmp_path):
    """WIFI_EXACT=1 (wifi edit's push): the router's own entries and stations go, the list is
    made as the box's own; the station that's the uplink now stays, used for its network;
    what export says afterwards is the list."""
    b = fruit_like(tmp_path)
    rc, _, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\n!Ritz::hotel-pass\nMarriott::", WIFI_EXACT="1")
    assert rc == 0, err
    assert "kept, it's the uplink right now" in err
    assert [x["name"] for x in b.committed("travelmate") if x["type"] == "uplink" and x["anon"]] == []
    assert b.get("wireless.trm_uplink4") is None and b.get("wireless.trm_uplink5") is None
    assert b.get("wireless.trm_uplink6.ssid") == "Marriott"
    rc, out, err = wifi(b, "export")
    assert rc == 0, err
    got = sorted({line.split("\t", 1)[1] for line in out.splitlines()})
    assert got == ["0\t0\tRitz::hotel-pass", "1\t0\tBespin::correct-horse", "1\t1\tMarriott::"], out
    rc, out, err = wifi(b, "sync", WIFI_LIST="Bespin::correct-horse\nMarriott::", WIFI_EXACT="1")
    rc, out, err = wifi(b, "export")
    assert "Ritz" not in out, out


# --- the clock: a router with no battery starts at its image's build date ---

DATE_FAKE = """#!/usr/bin/env python3
import os, sys, time
f = os.path.join(os.environ["OWRT_ROOT"], "clock")
args = [a for a in sys.argv[1:] if a != "-u"]
if args[:1] == ["-s"]:
    open(f, "w").write(args[1].lstrip("@"))
else:
    print(time.strftime(args[0][1:].replace("%s", open(f).read()), time.gmtime(int(open(f).read()))))
"""
OCT_17, DEC_22 = 1792273800, 1797958800        # 2026-10-17 and 2026-12-22, UTC


def clock_box(tmp_path: Path, at: int, sent: str, call: str):
    """<call> from openwrt-lib.sh on a box whose clock is <at>, sent CTL_NOW=<sent>: (stdout,
    stderr, the clock after, what ran)."""
    b = Box(tmp_path)
    b.write("fakebin/date", DATE_FAKE, 0o755)
    b.write("clock", str(at))
    text = b.script({"CTL_NOW": sent}, OPENWRT / "openwrt-lib.sh") + (
        '\nlog() { echo "$*" >&2; }; pass() { echo "PASS  $*"; }; warn() { echo "WARN  $*"; }\n' + call + "\n")
    rc, out, err = b._run([*SHELL, "-s"], stdin=text, extra={"PATH": f"{b.root / 'fakebin'}:{b.env()['PATH']}"})
    assert rc == 0, err
    return out, err, int(b.file("clock")), b.calls()


def test_a_clock_behind_is_set_from_the_computers_then_from_a_time_server(tmp_path):
    _, err, now, calls = clock_box(tmp_path, OCT_17, str(DEC_22), "sync_clock")
    assert now == DEC_22 and "the clock was at 2026-10-17" in err
    assert "ntpd -n -q -p pool.ntp.org" in calls


@pytest.mark.parametrize("at, sent", [(DEC_22, str(DEC_22 + 30)), (DEC_22, str(OCT_17)), (OCT_17, "")],
                         ids=["right", "ahead-of-the-computer", "no-time-sent"])
def test_a_clock_that_isnt_known_to_be_behind_is_left_to_the_time_server(tmp_path, at, sent):
    _, err, now, calls = clock_box(tmp_path, at, sent, "sync_clock")
    assert now == at and "the clock was" not in err
    assert "ntpd -n -q -p pool.ntp.org" in calls


@pytest.mark.parametrize("at, line", [(OCT_17, "WARN  the clock is at 2026-10-17"),
                                      (DEC_22, "PASS  clock: 2026-12-22")])
def test_check_says_when_the_clock_is_months_behind(tmp_path, at, line):
    assert line in clock_box(tmp_path, at, str(DEC_22), "check_clock")[0]


def test_packages_are_tried_again_after_a_short_drop(tmp_path):
    """A Wi-Fi uplink that drops while they download: init goes on once it's back."""
    b = fresh_router(tmp_path)
    b.uci("add system system")
    b.state(**{"apk-missing": "wireguard-tools kmod-wireguard", "apk-fails": "2"})
    rc, _, err = b.router("init", DEVICE="mcnugget")
    assert rc == 0, err
    adds = [c for c in b.calls() if c.startswith("apk add")]
    assert adds == ["apk add wireguard-tools kmod-wireguard"] * 3 and b.calls().count("sleep 20") == 2


def test_packages_that_never_install_stop_init_after_three_tries(tmp_path):
    b = fresh_router(tmp_path)
    b.uci("add system system")
    b.state(**{"apk-missing": "wireguard-tools", "apk-fails": "9"})
    rc, _, err = b.router("init", DEVICE="mcnugget")
    assert rc != 0 and "installing wireguard-tools failed, 3 times" in err
    assert len([c for c in b.calls() if c.startswith("apk add")]) == 3 and "init done" not in err


# --- Travelmate commits /etc/config/wireless itself: it's stopped while a step edits that ---

TRM_INIT = """#!/bin/sh
echo "init.d/travelmate $*" >> "$OWRT_ROOT/calls.log"
case "$1" in
    running) [ ! -e "$OWRT_ROOT/trm-stopped" ] ;;
    stop) [ -e "$OWRT_ROOT/trm-stopped" ] || cp "$OWRT_ROOT/uci/wireless.json" "$OWRT_ROOT/at-stop.json"
          touch "$OWRT_ROOT/trm-stopped" ;;
    start|restart) rm -f "$OWRT_ROOT/trm-stopped" ;;
esac
"""


def running_travelmate(tmp_path: Path) -> Box:
    b = wifi_box(tmp_path, "Bespin")
    b.write("etc/init.d/travelmate", TRM_INIT, 0o755)
    return b


@pytest.mark.parametrize("step, settings", [
    ("wifi-sync", {"WIFI_LIST": "Bespin::correct-horse"}),
    ("wifi-add", {"WIFI_SSID": "Cafe", "WIFI_PSK": "long-enough"}),
    ("ap-sync", {"AP_LIST": "Home::long-enough"}),
])
def test_travelmate_is_stopped_before_the_first_wifi_edit(tmp_path, step, settings):
    """dagobah, 2026-12-22: it committed a half-made station while connecting, and the sync's next
    uci set failed: "Invalid argument"."""
    b = running_travelmate(tmp_path)
    before = (b.root / "uci/wireless.json").read_text()
    rc, _, err = b.router(step, **settings)
    assert rc == 0, err
    assert (b.root / "at-stop.json").read_text() == before


def test_a_wifi_step_that_fails_takes_its_edits_back_and_starts_travelmate(tmp_path):
    """A box reached over that Wi-Fi must not be left with nothing keeping it connected."""
    b = running_travelmate(tmp_path)
    before = b.committed("wireless")
    rc, _, err = b.router("wifi-sync", WIFI_LIST="Bespin::correct-horse\n::no-name")
    assert rc != 0 and "a network name can't be empty" in err
    assert not (b.root / "trm-stopped").exists() and "init.d/travelmate start" in b.calls()
    assert b.committed("wireless") == before and b.show("wireless").count("owrt_sta_") == 0


def test_a_travelmate_that_isnt_running_is_left_stopped(tmp_path):
    b = running_travelmate(tmp_path)
    b.write("trm-stopped", "")
    rc, _, _ = b.router("wifi-remove", WIFI_SSID="Nowhere")
    assert rc == 0 and (b.root / "trm-stopped").exists()
