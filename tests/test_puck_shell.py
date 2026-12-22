"""puck.sh's steps run for real (M3, review 1795931347): the steps a jump's life goes through
(jump, jump-done, mode) on the OpenWrt target, under the shell harness, and the uplink's
refresh in tunnel-puck-exit with the Pi's rules (exit-debian.sh): the shell, not canned
stdout. Hotplug timing and the real wg/nft/iptables still need a puck."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from openwrt.harness import FAKES, IPTABLES_FAKE, OPENWRT, SHELL, TPK, Box, rooted

SETTINGS = {"PUCK_NAME": "puck1", "GATEWAY_NAME": "bossk", "TPK_LINK": "10.99.0.8/30", "TPK_ROUTING": "wgt"}
EXIT = "/usr/local/sbin/tunnel-puck-exit"
# macOS's sed wants a suffix after -i (GNU's and BusyBox's don't): give it one, here only.
SED_SHIM = r'''#!/usr/bin/env python3
import os, subprocess, sys
a = sys.argv[1:]
gnu = subprocess.run(["/usr/bin/sed", "--version"], capture_output=True).returncode == 0
if not gnu and "-i" in a:
    i = a.index("-i"); a = a[:i + 1] + [""] + a[i + 1:]
os.execv("/usr/bin/sed", ["sed", *a])
'''


class Puck(Box):
    """An OpenWrt puck: the box, with tunnel-puck's scripts and a tunnel-puck-exit that
    answers for the LAN (192.168.7.0/24) and logs each call."""

    def __init__(self, tmp: Path, zone: bool = True):
        super().__init__(tmp)
        (self.root / "etc/wireguard").mkdir(parents=True, exist_ok=True)
        (self.root / "run").mkdir(exist_ok=True)
        self.bin = tmp / "bin"
        self.bin.mkdir(exist_ok=True)
        for name, text in (("sed", SED_SHIM), ("iptables", IPTABLES_FAKE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.write(EXIT[1:], '#!/bin/sh\necho "exit $*" >> "$OWRT_ROOT/calls.log"\n'
                             'case "$1" in lan) echo 192.168.7.0/24 ;; own-lan) echo 10.20.30.0/24 ;; '
                             'uplink) echo phy0-sta0 ;; esac\n', 0o755)
        if zone:
            self.uci("set firewall.tpk_zone=zone", "set firewall.tpk_zone.name=tpk")   # made by link's setup

    def env(self, extra=None):
        e = super().env(extra)
        e["PATH"] = f"{self.bin}:{e['PATH']}"
        e["IPT_STATE"] = str(self.root / "ipt.json")
        return e

    def step(self, *args: str, **settings: str):
        text = self.script({**SETTINGS, **settings}, TPK / "ids.sh", TPK / "puck-lib.sh", OPENWRT / "openwrt-lib.sh",
                           TPK / "puck-openwrt.sh", TPK / "puck.sh")
        return self._run([*SHELL, "-s", "--", *args], stdin=text)

    def wg(self, name: str) -> str:
        return self.file(f"etc/wireguard/{name}") or ""


def value(text: str, key: str) -> str:
    m = re.search(rf"^{key} = (.*)$", text, re.M)
    return m.group(1) if m else ""


@pytest.fixture
def puck(tmp_path):
    return Puck(tmp_path)


def test_jump_main_makes_the_jump_and_a_jump_file_whose_keys_pair_with_it(puck):
    rc, out, err = puck.step("jump", "main")
    assert rc == 0, err
    conf, jfile = puck.wg("wgpke_bossk.conf"), puck.wg("jump-for-gateway2.conf")
    assert out.strip() == f"JUMPFILE={puck.root}/etc/wireguard/jump-for-gateway2.conf"
    # link 10.99.0.8/30 is n=2: jump servers 10.98.2.1/.2, port 51822 + 3n
    assert value(conf, "Address") == "10.98.2.1/30" and value(conf, "ListenPort") == "51828"
    assert f"PostUp = {puck.root}{EXIT} up %i egress\n" in conf
    assert value(conf, "AllowedIPs") == "10.98.2.2/32"
    assert value(jfile, "Address") == "10.98.2.2/32" and value(jfile, "Endpoint") == "10.99.0.10:51828"
    # each side holds the other's public key: the jump file's private key is the gateway's
    pub = subprocess.run(["python3", str(FAKES / "wg"), "pubkey"], input=value(jfile, "PrivateKey"),
                         capture_output=True, text=True, env=puck.env()).stdout.strip()
    assert value(conf, "PublicKey") == pub
    assert value(jfile, "PublicKey") == puck.wg("wgpke_bossk.pub").strip()
    # netifd has it, in tunnel-puck's zone, and it was brought up
    assert puck.get("network.wgpke_bossk.listen_port") == "51828"
    assert "wgpke_bossk" in (puck.get("firewall.tpk_zone.network") or "").split()
    assert "ifup wgpke_bossk" in puck.calls()
    assert puck.committed("network")


def test_jump_again_keeps_its_keys_and_jump_done_deletes_the_file(puck):
    assert puck.step("jump", "main")[0] == 0
    key = puck.wg("wgpke_bossk.key")
    rc, out, err = puck.step("jump", "main")
    assert (rc, out.strip()) == (0, "JUMP=exists"), err
    assert puck.wg("wgpke_bossk.key") == key                              # no new keys without TPK_RENEW=1
    assert puck.step("jump-done", "main")[0] == 0
    assert not (puck.root / "etc/wireguard/jump-for-gateway2.conf").exists()
    assert puck.wg("wgpke_bossk.conf")                                    # the jump itself stays


def test_jump_lanonly_says_the_lan_and_its_map(puck):
    rc, out, err = puck.step("jump", "lanonly")
    assert rc == 0, err
    assert out.splitlines()[:2] == ["LAN=10.100.2.0/24", "PUCK_LAN=192.168.7.0/24"]
    assert f"PostUp = {puck.root}{EXIT} up %i lan 10.100.2.0/24\n" in puck.wg("wgpkl_bossk.conf")
    assert value(puck.wg("wgpkl_bossk.conf"), "Address") == "10.98.2.9/30"


def test_jump_pucklan_says_its_map_and_lets_the_links_zone_into_the_lan(puck):
    """The puck's own LAN: the jump .13/.14 on its own port, mode puck with PUCK_MAP (or
    JUMP_PUCKLAN_MAP), and fw4 forwards tunnel-puck's zone to lan."""
    puck.uci("set firewall.lan_zone=zone", "set firewall.lan_zone.name=lan")
    rc, out, err = puck.step("jump", "pucklan")
    assert rc == 0, err
    assert out.splitlines()[:2] == ["LAN=10.101.2.0/24", "PUCK_LAN=10.20.30.0/24"]
    conf = puck.wg("wgpkp_bossk.conf")
    assert f"PostUp = {puck.root}{EXIT} up %i puck 10.101.2.0/24\n" in conf
    assert value(conf, "Address") == "10.98.2.13/30" and value(conf, "ListenPort") == "52016"
    assert value(puck.wg("jump-for-gateway2-pucklan.conf"), "Endpoint") == "10.99.0.10:52016"
    assert (puck.get("firewall.tpk_fwd_lan.src"), puck.get("firewall.tpk_fwd_lan.dest")) == ("tpk", "lan")
    assert "wgpkp_bossk" in (puck.get("firewall.tpk_zone.network") or "").split()
    rc, out, err = puck.step("jump", "pucklan", TPK_RENEW="1", JUMP_PUCKLAN_MAP="192.168.101.0/24")
    assert rc == 0 and out.splitlines()[0] == "LAN=192.168.101.0/24", err
    assert " up %i puck 192.168.101.0/24\n" in puck.wg("wgpkp_bossk.conf")


def test_jump_pucklan_needs_a_lan_zone(puck):
    rc, _, err = puck.step("jump", "pucklan")
    assert rc == 1 and "no firewall zone named lan" in err
    assert not puck.wg("wgpkp_bossk.conf")


def test_a_jump_from_before_the_map_gains_it_on_the_next_jump(puck):
    assert puck.step("jump", "lan")[0] == 0
    conf = puck.root / "etc/wireguard/wgpka_bossk.conf"
    conf.write_text(conf.read_text().replace(" egress+lan 10.100.2.0/24\n", " egress+lan\n"))
    rc, out, err = puck.step("jump", "lan")
    assert rc == 0 and "JUMP=exists" in out, err
    assert "up %i egress+lan 10.100.2.0/24\n" in conf.read_text()
    assert puck.calls().index("ifdown wgpka_bossk") < len(puck.calls()) - 1   # restarted for it


def test_mode_switches_an_exit_and_refuses_what_it_cant(puck):
    assert puck.step("jump", "main")[0] == 0 and puck.step("jump", "lanonly")[0] == 0
    assert puck.step("mode", "wgpke_bossk")[1].strip() == "MODE=egress"
    rc, _, err = puck.step("mode", "wgpke_bossk", "egress+lan")
    assert rc == 0, err
    assert "up %i egress+lan 10.100.2.0/24\n" in puck.wg("wgpke_bossk.conf")
    assert puck.step("mode", "wgpke_bossk")[1].strip() == "MODE=egress+lan"
    assert "ifdown wgpke_bossk" in puck.calls() and puck.calls()[-1] != "ifdown wgpke_bossk"
    rc, _, err = puck.step("mode", "wgpke_bossk", "egress")
    assert rc == 0 and "up %i egress\n" in puck.wg("wgpke_bossk.conf"), err     # and back, the map gone
    rc, _, err = puck.step("mode", "wgpkl_bossk", "egress")
    assert rc == 1 and "it stays lan" in err
    puck.uci("set firewall.lan_zone=zone", "set firewall.lan_zone.name=lan")
    assert puck.step("jump", "pucklan")[0] == 0
    rc, _, err = puck.step("mode", "wgpkp_bossk", "egress+lan")
    assert rc == 1 and "it stays puck" in err
    rc, _, err = puck.step("mode", "wgpke_bossk", "everything")
    assert rc == 1 and "mode <interface> [egress|egress+lan]" in err
    rc, _, err = puck.step("mode", "wgpk_bossk", "egress")
    assert rc == 1 and "has no exit" in err



def test_update_replaces_old_files_without_a_gateway_and_touches_no_link(puck):
    """A puck with no gateway: link and exit never run there, so its service and hook stayed old."""
    service, hook = "etc/init.d/tunnel-puck", "etc/hotplug.d/iface/90-tunnel-puck"
    puck.write(service, "#!/bin/sh\n# old\n", 0o755)
    puck.write(hook, "#!/bin/sh\n# old\n", 0o755)
    puck.uci("set network.lan=interface", "set network.lan.proto=static")
    network = puck._uci(["show", "network"])
    assert "network.lan" in network[1]
    rc, _, err = puck.step("update", GATEWAY_NAME="", TPK_LINK="", TPK_ROUTING="")
    assert rc == 0, err
    assert "tunnel-puck-gateway held" in puck.file(service) and "ifup|ifdown|ifupdate" in puck.file(hook)
    assert puck.file("etc/hotplug.d/iface/92-owrt-uplinks") and puck.file("lib/upgrade/keep.d/tunnel-puck")
    assert puck.file("usr/local/sbin/owrt-wifi") is None                  # wifi sync's to put there
    assert puck._uci(["show", "network"]) == network
    disruptive = [c for c in puck.calls() if re.match(r"(ifup|ifdown|apk|opkg|wifi)\b", c) or "restart" in c]
    assert not disruptive, puck.calls()
    puck.write("usr/local/sbin/owrt-wifi", "#!/bin/sh\n# old\n", 0o755)
    assert puck.step("update", GATEWAY_NAME="", TPK_LINK="", TPK_ROUTING="")[0] == 0
    assert "had given up on it" in puck.file("usr/local/sbin/owrt-wifi")


def test_link_again_keeps_a_tpk_links_lan_map(puck):
    """TPK_ROUTING=tpk: the link is the exit. link wrote its PostUp with the mode alone, so a
    link after mode egress+lan dropped the 10.100.n map (the README: it moves with the puck)."""
    link = {"GATEWAY_PUBKEY": "pub-gateway", "GATEWAY_HOST": "bossk.example", "PUCK_PORT": "51900",
            "TPK_ROUTING": "tpk"}
    assert puck.step("link", **link)[0] == 0
    rc, _, err = puck.step("mode", "wgpk_bossk", "egress+lan", TPK_ROUTING="tpk")
    assert rc == 0, err
    rc, _, err = puck.step("link", **link)
    assert rc == 0, err
    assert "up %i egress+lan 10.100.2.0/24\n" in puck.wg("wgpk_bossk.conf"), puck.wg("wgpk_bossk.conf")

# --- the uplink's refresh: tunnel-puck-exit with the Pi's rules ---

def exit_script(puck: Puck) -> Path:
    """tunnel-puck-exit as tpk-ctl installs it on a Pi (reach.exit_script): exit-debian.sh's rules in."""
    text = (TPK / "tunnel-puck-exit").read_text().replace("# @rules@\n", (TPK / "exit-debian.sh").read_text(), 1)
    return puck.write(EXIT[1:], rooted(text, puck.root), 0o755)


def rules(puck: Puck) -> dict:
    p = puck.root / "ipt.json"
    return json.loads(p.read_text()) if p.exists() else {}


def test_refresh_moves_an_exit_to_a_new_uplink_and_its_lan(puck):
    """A LAN exit up on phy0-sta0 (192.168.3.0/24); the puck moves to eth1 on 192.168.50.0/24:
    refresh takes the old uplink's rules away and puts the exit up on the new one, the map
    pointed at the new LAN, and says so in its state. Run again, it changes nothing; with
    no uplink at all, it leaves things as they are."""
    script = exit_script(puck)
    puck.write("etc/wireguard/wgpka_bossk.conf", f"[Interface]\nPostUp = {script} up %i egress+lan 10.100.2.0/24\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    puck.up("wgpka_bossk")
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    rc, _, err = run("up", "wgpka_bossk", "egress+lan", "10.100.2.0/24")
    assert rc == 0, err
    before = rules(puck)
    assert "-i wgpka_bossk -o phy0-sta0 -d 192.168.3.2/24 -j ACCEPT" in json.dumps(before)
    assert before["nat"]["PREROUTING"] == ["-i wgpka_bossk -d 10.100.2.0/24 -j NETMAP --to 192.168.3.0/24"]

    puck.state(route="default via 192.168.50.1 dev eth1\n", addr_eth1="192.168.50.7/24")
    rc, _, err = run("refresh")
    assert rc == 0, err
    after = json.dumps(rules(puck))
    assert "phy0-sta0" not in after             # its NAT rule too: no other exit was on that uplink
    assert "-i wgpka_bossk -o eth1 -d 192.168.50.7/24 -j ACCEPT" in after
    assert rules(puck)["nat"]["PREROUTING"] == ["-i wgpka_bossk -d 10.100.2.0/24 -j NETMAP --to 192.168.50.0/24"]
    assert puck.file("run/tunnel-puck-exit.wgpka_bossk").split() == ["eth1", "192.168.50.7/24", "egress+lan",
                                                                    "10.100.2.0/24", "-", "off"]     # a Pi
    settled = rules(puck)
    assert run("refresh")[0] == 0 and rules(puck) == settled              # nothing changed: nothing moves
    puck.state(route="")
    assert run("refresh")[0] == 0 and rules(puck) == settled              # no network right now


def test_refresh_passes_over_an_interface_with_no_exit(puck):
    script = exit_script(puck)
    puck.write("etc/wireguard/wgpk_bossk.conf", "[Interface]\nAddress = 10.99.0.10/30\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    puck.up("wgpk_bossk")
    assert puck._run([*SHELL, str(script), "refresh"])[0] == 0
    assert rules(puck) == {}


# --- M7 (review 1795931347): the LAN remap when the uplink changes, and what sets it off ---

def hook(script: str, var: str) -> str:
    """The body puck-<target>.sh installs at $<var> (its put ... <<'EOF' heredoc), as written."""
    text = (TPK / script).read_text()
    start = text.index(f'put 755 "${var}" <<\'EOF\'\n') + len(f'put 755 "${var}" <<\'EOF\'\n')
    return text[start:text.index("\nEOF\n", start) + 1]


def openwrt_exit(puck: Puck) -> Path:
    text = (TPK / "tunnel-puck-exit").read_text().replace("# @rules@\n", (TPK / "exit-openwrt.sh").read_text(), 1)
    return puck.write(EXIT[1:], rooted(text, puck.root), 0o755)


def test_openwrt_refresh_points_the_lan_map_at_the_new_lan(puck):
    """The away-from-home promise on OpenWrt: a LAN jump's map (10.100.2.0/24) follows the puck
    from 192.168.3.0/24 to 192.168.50.0/24: refresh takes the old chains away, then dnats the
    map onto the new /24 and accepts only it out the new uplink."""
    script = openwrt_exit(puck)
    puck.write("etc/wireguard/wgpka_bossk.conf", f"[Interface]\nPostUp = {script} up %i egress+lan 10.100.2.0/24\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    puck.up("wgpka_bossk")
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    assert run("up", "wgpka_bossk", "egress+lan", "10.100.2.0/24")[0] == 0
    first = puck.file("nft.in")
    assert "add rule inet tunnel_puck m_wgpka_bossk ip daddr 10.100.2.0/24 dnat ip prefix to 192.168.3.0/24" in first
    assert 'add rule inet tunnel_puck x_wgpka_bossk oifname "phy0-sta0" ip daddr 192.168.3.2/24 accept' in first

    puck.state(route="default via 192.168.50.1 dev eth1\n", addr_eth1="192.168.50.7/24")
    mark = len(puck.calls())
    rc, _, err = run("refresh")
    assert rc == 0, err
    moved = puck.file("nft.in")[len(first):]
    assert "dnat ip prefix to 192.168.50.0/24" in moved and "192.168.3." not in moved
    assert 'oifname "eth1" ip daddr 192.168.50.7/24 accept' in moved
    calls = puck.calls()[mark:]
    down = calls.index('nft delete chain inet tunnel_puck m_wgpka_bossk')
    assert down < calls.index("nft add chain inet tunnel_puck m_wgpka_bossk")     # the old map, gone first
    assert puck.file("run/tunnel-puck-exit.wgpka_bossk").split()[:2] == ["eth1", "192.168.50.7/24"]


def test_a_puck_exit_maps_its_own_lan_and_keeps_replies_off_the_routers_tunnel(puck):
    """Mode puck on OpenWrt: the map dnats onto the router's own LAN (br-lan), only that is
    let out of the jump, and the reply rule (pref 2590, to 10.98/16 by main's own routes)
    stands while any puck exit is up: the last one's down takes it away. A new uplink
    changes nothing for it."""
    script = openwrt_exit(puck)
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", l3_lan="br-lan",
               **{"addr_phy0-sta0": "192.168.3.2/24", "addr_br-lan": "10.20.30.1/24"})
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    rule = "to 10.98.0.0/16 lookup main suppress_prefixlength 0 pref 2590"
    for ifc in ("wgpkp_bossk", "wgpkp_ig88"):
        puck.write(f"etc/wireguard/{ifc}.conf", f"[Interface]\nPostUp = {script} up %i puck 192.168.101.0/24\n")
        puck.up(ifc)
        rc, _, err = run("up", ifc, "puck", "192.168.101.0/24")
        assert rc == 0, err
    rules = puck.file("state/rules")
    assert rules == rule + "\n"                                          # once, for both
    nft = puck.file("nft.in")
    assert "ip daddr 192.168.101.0/24 dnat ip prefix to 10.20.30.0/24" in nft
    assert 'oifname "br-lan" ip daddr 10.20.30.1/24 accept' in nft and "phy0-sta0" not in nft
    assert puck.file("run/tunnel-puck-exit.wgpkp_bossk").split()[:3] == ["br-lan", "10.20.30.1/24", "puck"]
    before = puck.file("nft.in")
    puck.state(route="default via 192.168.50.1 dev eth1\n", addr_eth1="192.168.50.7/24")
    assert run("refresh")[0] == 0
    assert puck.file("nft.in") == before                                  # its LAN didn't move
    assert run("down", "wgpkp_bossk")[0] == 0
    assert puck.file("state/rules") == rule + "\n"                       # ig88's still needs it
    assert run("down", "wgpkp_ig88")[0] == 0
    assert puck.file("state/rules") == ""


def test_a_puck_exit_with_no_lan_of_its_own_forwards_nothing(puck):
    script = openwrt_exit(puck)
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    rc, _, err = puck._run([*SHELL, str(script), "up", "wgpkp_bossk", "puck", "192.168.101.0/24"])
    assert rc == 1 and "no LAN of the puck's own" in err
    assert "x_wgpkp_bossk" not in (puck.file("nft.in") or "")
    assert not (puck.file("state/rules") or "")


def test_a_lan_jump_on_an_uplink_with_no_address_gets_no_map(puck):
    """No LAN to map to (an uplink with no IPv4 yet): no dnat at all, never one to the old LAN."""
    script = openwrt_exit(puck)
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    assert run("up", "wgpkl_bossk", "lan", "10.100.2.0/24")[0] == 0
    puck.state(route="default via 10.0.0.1 dev eth1\n")
    puck.write("etc/wireguard/wgpkl_bossk.conf", f"[Interface]\nPostUp = {script} up %i lan 10.100.2.0/24\n")
    puck.up("wgpkl_bossk")
    before = puck.file("nft.in")
    rc, _, err = run("refresh")
    assert rc == 0, err
    assert "dnat" not in puck.file("nft.in")[len(before):]
    assert "nft delete chain inet tunnel_puck m_wgpkl_bossk" in puck.calls()


@pytest.mark.parametrize("interface,action,refresh", [
    ("eth1", "up", True), ("wlan0", "down", True), ("eth1", "dhcp4-change", True),
    ("eth1", "pre-up", False), ("wgpk_bossk", "up", False), ("wgpka_bossk", "down", False),
    ("pucknet", "up", False), ("pucknet", "down", False)])
def test_networkmanager_refreshes_on_a_network_change_only(puck, interface, action, refresh):
    """The Pi: NetworkManager's dispatcher runs refresh when a network comes, goes or gets a new
    lease, never for tunnel-puck's own interfaces (wg-quick runs their exit itself)."""
    d = puck.write("etc/NetworkManager/dispatcher.d/90-tunnel-puck",
                   rooted(hook("puck-debian.sh", "DISPATCHER"), puck.root), 0o755)
    assert puck._run([*SHELL, str(d), interface, action])[0] == 0
    assert ("exit refresh" in puck.calls()) is refresh


def test_openwrt_hotplug_refreshes_on_an_uplink_and_runs_a_jumps_own_exit(puck):
    """OpenWrt's hotplug hook: another interface coming or going runs refresh; a jump coming up
    runs its exit with its config's mode and map; going down, its exit's down."""
    h = puck.write("etc/hotplug.d/iface/90-tunnel-puck", rooted(hook("puck-openwrt.sh", "HOTPLUG"), puck.root), 0o755)
    puck.write("etc/wireguard/wgpka_bossk.conf",
               f"[Interface]\nPostUp = {puck.root}{EXIT} up %i egress+lan 10.100.2.0/24\n")
    puck.write("var/run/tunnel-puck.stopped", "")                       # no bringing links up here
    for iface, action in (("wwan", "ifup"), ("wgpka_bossk", "ifup"), ("wgpka_bossk", "ifdown"), ("wan", "ifupdate"),
                          ("pucknet", "ifup"), ("pucknet", "ifdown")):                 # pucknet: not an uplink
        rc, _, err = puck._run([*SHELL, str(h)], extra={"INTERFACE": iface, "ACTION": action})
        assert rc == 0, err
    assert [c for c in puck.calls() if c.startswith("exit ")] == [
        "exit refresh", "exit up wgpka_bossk egress+lan 10.100.2.0/24", "exit down wgpka_bossk", "exit refresh"]


# --- M2 (review 1795931347): one OpenWrt box that is a puck and a wrt router at once ---

ROUTER_CONF = """# wireguard-tools client: warp.r1 on dengar
[Interface]
PrivateKey = cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA=
Address = 10.77.1.5/32
MTU = 1280

[Peer]
PublicKey = cHVibGlja2V5cHVibGlja2V5cHVibGlja2V5cHViMDA=
Endpoint = dengar.example:51820
AllowedIPs = 0.0.0.0/0, ::/0
"""
WIFI_LIST = "Bespin::correct-horse\nCafe::"


def dual_box(tmp_path: Path) -> Puck:
    """A router as OpenWrt ships it (a LAN, a wan zone, two radios, Travelmate), with wrt's helper
    installed and tunnel-puck's scripts: both roles' steps run on the one uci."""
    b = Puck(tmp_path, zone=False)
    b.uci("set network.lan=interface", "set network.lan.device=br-lan", "set network.wan=interface",
          "add firewall zone", "set firewall.@zone[0].name=lan", "add firewall zone", "set firewall.@zone[1].name=wan",
          "add_list firewall.@zone[1].network=wan", "add firewall forwarding", "set firewall.@forwarding[0].src=lan",
          "set firewall.@forwarding[0].dest=wan",
          "set wireless.radio0=wifi-device", "set wireless.radio0.band=2g",
          "set wireless.radio1=wifi-device", "set wireless.radio1.band=5g", "set travelmate.global=travelmate")
    b.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    b.install_helper()
    return b


def owned(b: Box, prefix: str) -> str:
    """The sections one role owns (tpk_*, wr_*, owrt_*), as uci shows them, plus the entries it
    adds to sections it doesn't own (the wan zone's networks, the tpk zone's interfaces)."""
    lines = [x for pkg in ("network", "firewall", "wireless", "travelmate") for x in b.show(pkg).splitlines()
             if re.match(rf"^\w+\.{prefix}", x)]
    return "\n".join(lines)


def test_both_roles_on_one_box_keep_each_others_zones(tmp_path):
    """M2: a box that's a puck and a wrt router: each role's steps leave the other's firewall
    zones, forwardings, networks and Wi-Fi as they were, and the box's own lan/wan as well.
    Order as a person would: puck link and jump; router sync; Wi-Fi from both; exit base;
    wrt use and the kill switch; then each role again, changing nothing."""
    b = dual_box(tmp_path)
    shipped = [x for x in b.show("firewall").splitlines() if ".@" in x]      # the box's own zones and forwarding
    link = {"GATEWAY_PUBKEY": "pub-gateway", "GATEWAY_HOST": "bossk.example", "PUCK_PORT": "51900"}
    rc, out, err = b.step("link", **link)
    assert rc == 0, err
    assert b.get("firewall.tpk_zone.name") == "tpk" and b.get("firewall.tpk_fwd_wan.dest") == "wan"
    assert b.step("jump", "main")[0] == 0
    puck = owned(b, "tpk_")
    assert "wgpke_bossk" in (b.get("firewall.tpk_zone.network") or "").split()

    rc, _, err = b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{ROUTER_CONF}")
    assert rc == 0, err
    router = owned(b, "wr_")
    assert b.get("firewall.wr_tun_zone.network") == "wg_dengar_wp"
    assert owned(b, "tpk_") == puck                                       # the router's sync kept the puck's

    rc, _, err = b.step("wifi-sync", WIFI_LIST=WIFI_LIST)
    assert rc == 0, err
    wifi = owned(b, "owrt_")
    assert "owrt_sta_1_radio0" in wifi
    rc, _, err = b.router("wifi-sync", WIFI_LIST=WIFI_LIST)
    assert rc == 0, err
    assert owned(b, "owrt_") == wifi                                      # one list, one result, from either role

    script = openwrt_exit(b)
    assert b._run([*SHELL, str(script), "base"])[0] == 0
    rc, _, err = b.wrt("use", "wg_dengar_wp")
    assert rc == 0, err
    rc, _, err = b.wrt("killswitch", "on")
    assert rc == 0, err
    assert b.get("firewall.wr_block.enabled") == "1"
    assert owned(b, "tpk_") == puck and owned(b, "owrt_") == wifi         # the kill switch is wrt's alone
    router = owned(b, "wr_")

    assert b.step("jump", "main")[0] == 0 and b.step("link", **link)[0] == 0
    assert owned(b, "wr_") == router                                      # the puck again kept the router's
    assert b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{ROUTER_CONF}")[0] == 0
    assert owned(b, "tpk_") == puck
    # the box's own lan and wan zones and lan -> wan as shipped; wan gains only the Wi-Fi uplink
    assert [x for x in b.show("firewall").splitlines() if ".@" in x] == [
        x + " 'owrt_wwan'" if x == "firewall.@zone[1].network='wan'" else x for x in shipped]


def test_openwrt_puck_has_the_https_steps(puck):
    """The puck's steps reach openwrt-lib.sh's (tested with router.sh in test_openwrt_shell.py)."""
    puck.write("etc/init.d/uhttpd", "#!/bin/sh\n", 0o755)
    puck.uci("set uhttpd.main=uhttpd", "add_list uhttpd.main.listen_https=0.0.0.0:443",
             "set uhttpd.main.redirect_https=1")
    rc, out, err = puck.step("https-show")
    assert rc == 0 and out.startswith("https: on ("), err
    rc, _, err = puck.step("https-off")
    assert rc == 0 and puck.get("uhttpd.main.listen_https") is None, err


# --- one gateway's link or clients off (tunnel-puck-gateway), kept through reboots ---

GW = "/usr/local/sbin/tunnel-puck-gateway"


def gw_puck(puck: Puck) -> Puck:
    """Two gateways, each a link and a jump, all up, and the helper installed as tpk-ctl does."""
    for i in ("wgpk_bossk", "wgpke_bossk", "wgpk_dengar", "wgpke_dengar"):
        puck.write(f"etc/wireguard/{i}.conf", "[Interface]\n")
    puck.up("wgpk_bossk", "wgpke_bossk", "wgpk_dengar", "wgpke_dengar")
    puck.write(GW[1:], rooted((TPK / "tunnel-puck-gateway").read_text(), puck.root), 0o755)
    return puck


def gw(puck: Puck, *args: str):
    return puck._run([*SHELL, str(puck.root / GW[1:]), *args])


def ups(puck: Puck):
    return sorted(i for i in ("wgpk_bossk", "wgpke_bossk", "wgpk_dengar", "wgpke_dengar") if puck.is_up(i))


def test_clients_off_takes_the_jumps_down_and_keeps_the_link_and_the_other_gateway(puck):
    gw_puck(puck)
    rc, out, err = gw(puck, "bossk", "clients-off")
    assert rc == 0, err
    assert out.strip() == "bossk: clients off, the link up"
    assert ups(puck) == ["wgpk_bossk", "wgpk_dengar", "wgpke_dengar"]
    assert puck.file("etc/tunnel-puck/off/bossk") == "clients\n"        # in /etc: through reboots


def test_link_off_takes_the_link_and_its_jumps_down_and_on_brings_both_back(puck):
    gw_puck(puck)
    assert gw(puck, "bossk", "link-off")[0] == 0
    assert ups(puck) == ["wgpk_dengar", "wgpke_dengar"]
    assert puck.file("etc/tunnel-puck/off/bossk") == "link\n"
    rc, out, _ = gw(puck, "bossk", "on")
    assert rc == 0 and out.strip() == "bossk: on"
    assert ups(puck) == ["wgpk_bossk", "wgpk_dengar", "wgpke_bossk", "wgpke_dengar"]
    assert puck.file("etc/tunnel-puck/off/bossk") is None


def test_held_says_which_stay_down_and_why(puck):
    gw_puck(puck)
    gw(puck, "bossk", "clients-off")
    rc, out, _ = gw(puck, "held", "wgpke_bossk")
    assert rc == 0 and "bossk's clients are off" in out
    assert gw(puck, "held", "wgpk_bossk")[0] == 1          # the link stays up
    assert gw(puck, "held", "wgpke_dengar")[0] == 1
    puck.write("var/run/tunnel-puck.stopped", "")          # all of tunnel-puck off holds every one
    rc, out, _ = gw(puck, "held", "wgpke_dengar")
    assert rc == 0 and "tunnel-puck is off" in out


@pytest.mark.parametrize("args", [("ig88", "link-off"), ("../etc", "on"), ("bossk", "sideways"), ()])
def test_an_unknown_gateway_a_path_or_a_bad_word_is_refused_and_changes_nothing(puck, args):
    gw_puck(puck)
    rc, _, _ = gw(puck, *args)
    assert rc != 0
    assert ups(puck) == ["wgpk_bossk", "wgpk_dengar", "wgpke_bossk", "wgpke_dengar"]
    assert not (puck.root / "etc/tunnel-puck/off").exists()


def init_script(puck: Puck) -> Path:
    text = (TPK / "puck-openwrt.sh").read_text()
    start = text.index("put 755 /etc/init.d/tunnel-puck <<'EOF'\n") + len("put 755 /etc/init.d/tunnel-puck <<'EOF'\n")
    body = text[start:text.index("\nEOF\n", start) + 1]
    return puck.write("etc/init.d/tunnel-puck", rooted(body, puck.root), 0o755)


def test_the_service_start_and_the_hotplug_hook_leave_a_switched_off_gateway_down(puck):
    """After a reboot (the service's start) or an uplink coming up (the hook), the gateway
    switched off stays as it was set; the other comes up."""
    gw_puck(puck)
    gw(puck, "bossk", "link-off")
    gw(puck, "dengar", "clients-off")
    for i in ("wgpk_dengar", "wgpk_bossk", "wgpke_bossk", "wgpke_dengar"):
        (puck.root / "state" / "up" / i).unlink(missing_ok=True)     # a reboot: everything down
    init = init_script(puck)
    rc, _, err = puck._run([*SHELL, "-c", f'. "{init}"; start'])
    assert rc == 0, err
    assert ups(puck) == ["wgpk_dengar"]
    puck.write("etc/rc.d/tunnel-puck", "")                  # enabled, as the hook checks
    puck.write(EXIT[1:], "#!/bin/sh\n", 0o755)
    h = puck.write("etc/hotplug.d/iface/90-tunnel-puck", rooted(hook("puck-openwrt.sh", "HOTPLUG"), puck.root), 0o755)
    (puck.root / "state" / "up" / "wgpk_dengar").unlink()
    rc, _, err = puck._run([*SHELL, str(h)], extra={"INTERFACE": "wwan", "ACTION": "ifup"})
    assert rc == 0, err
    assert ups(puck) == ["wgpk_dengar"]


def test_a_jump_made_while_its_gateways_clients_are_off_stays_down_and_says_why(puck):
    gw_puck(puck)
    gw(puck, "bossk", "clients-off")
    (puck.root / "etc/wireguard/wgpke_bossk.conf").unlink()
    rc, _, err = puck.step("jump", "main")
    assert rc == 0, err
    assert "ifup wgpke_bossk" not in puck.calls()
    assert "wgpke_bossk stays down: bossk's clients are off" in err


def test_status_says_each_gateways_switch(tmp_path):
    root = tmp_path / "box"
    for i in ("wgpk_bossk", "wgpk_dengar", "wgpke_dengar"):
        (root / "etc/wireguard").mkdir(parents=True, exist_ok=True)
        (root / "etc/wireguard" / f"{i}.conf").write_text("[Interface]\n")
    (root / "etc/tunnel-puck/off").mkdir(parents=True)
    (root / "etc/tunnel-puck/off/dengar").write_text("clients\n")
    text = (TPK / "luci" / "tunnel-puck-status").read_text()
    part = text[text.index("for f in /etc/wireguard/wgpk_*.conf"):text.index("[ ! -e /var/run/tunnel-puck.stopped ]")]
    r = subprocess.run(["sh", "-c", part.replace("/etc/", f"{root}/etc/")], capture_output=True, text=True)
    assert r.stdout.splitlines() == ["GATEWAY bossk on", "GATEWAY dengar clients"], r.stderr


UBUS = r'''#!/bin/sh
# list: the interfaces; call <if> status: its JSON, from a file the test writes
case "$1" in
    list) for f in "$OWRT_ROOT"/ubus/*; do echo "network.interface.${f##*/}"; done ;;
    call) cat "$OWRT_ROOT/ubus/${2#network.interface.}" ;;
esac
'''
JSONFILTER = r'''#!/usr/bin/env python3
import json, sys
d, path = json.load(sys.stdin), sys.argv[2][2:].split(".")
for k in path:
    d = d.get(k) if isinstance(d, dict) else None
if d is None:
    sys.exit(1)
print(d)
'''


def test_status_names_the_uplinks_dhcp_server(tmp_path):
    """The page's line for who gave the uplink its address: the interface carrying the
    default route, its IPv4 one (its IPv6 twin, the same device, has no DHCP server)."""
    root, bin_ = tmp_path / "box", tmp_path / "bin"
    (root / "ubus").mkdir(parents=True)
    bin_.mkdir()
    for name, body in (("ubus", UBUS), ("jsonfilter", JSONFILTER),
                       ("ip", "#!/bin/sh\necho 'default via 192.168.100.1 dev eth0.1 proto static'\n")):
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    (root / "ubus/lan").write_text('{"l3_device": "br-lan"}')
    (root / "ubus/owrt_wan").write_text('{"l3_device": "eth0.1", "data": {"dhcpserver": "192.168.100.1"}}')
    (root / "ubus/owrt_wan6").write_text('{"l3_device": "eth0.1", "data": {}}')
    text = (TPK / "luci" / "tunnel-puck-status").read_text()
    part = text[text.index("up=$(ip -4 route show default"):text.index("owrt_wifi_state\n", text.index("up=$("))]
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "OWRT_ROOT": str(root)}
    r = subprocess.run(["sh", "-c", part], capture_output=True, text=True, env=env)
    assert r.stdout.splitlines() == ["UPLINK=eth0.1", "UPLINK_DHCP=192.168.100.1"], r.stderr


def test_test_link_skips_a_link_switched_off_on_the_page(puck):
    gw_puck(puck)
    puck.write("etc/tunnel-puck/off/bossk", "link\n")
    rc, out, err = puck.step("test-link")
    assert rc == 0, err
    assert out.splitlines()[-1] == "OFF=link" and "FAIL" not in out


def test_test_link_skips_the_jumps_when_the_clients_are_off(puck):
    gw_puck(puck)
    puck.write("etc/tunnel-puck/off/bossk", "clients\n")
    _, out, _ = puck.step("test-link")
    assert "OFF=clients" in out.splitlines()
    assert "wgpke_bossk" not in out and "wgpk_bossk is up" in out


def test_status_names_a_gateway_switched_off_on_the_page(puck):
    gw_puck(puck)
    puck.write("etc/tunnel-puck/off/dengar", "clients\n")
    _, out, _ = puck.step("status")
    assert [line for line in out.splitlines() if line.startswith("OFF ")] == ["OFF dengar clients"]


def test_clients_off_refuses_a_gateway_with_no_jumps(puck):
    gw_puck(puck)
    puck.write("etc/wireguard/wgpk_vps.conf", "[Interface]\n")     # a tpk gateway: the link, no jumps
    rc, _, err = gw(puck, "vps", "clients-off")
    assert rc == 1 and "vps has no jumps here" in err
    assert puck.file("etc/tunnel-puck/off/vps") is None


# --- what a backup or a reflash keeps (OpenWrt's keep.d lists) ---

def kept_patterns(b: Box) -> list:
    d = b.root / "lib/upgrade/keep.d"
    return [line.replace(str(b.root), "") for f in sorted(d.iterdir()) for line in f.read_text().splitlines()
            if line and not line.startswith("#")] if d.is_dir() else []     # as on the box: the harness's root off


def is_kept(path: str, patterns: list) -> bool:
    import fnmatch
    return any(path == p or (p.endswith("/") and path.startswith(p)) or fnmatch.fnmatch(path, p) for p in patterns)


def test_every_file_the_tools_leave_on_a_box_is_in_its_backups(tmp_path):
    """sysupgrade -b (LuCI's Backup) and a reflash keeping settings carry /etc/config and the
    keep.d lists: each tool's files must be in one, or a restored box loses them (the puck's
    keys among them). Both roles on one box, as a person sets it up; the files tpk-ctl and
    wrt-ctl place from this machine too. A new file the tools install fails here until listed."""
    import sys
    sys.path.insert(0, str(TPK.parents[2]))
    from wgt.tpk import reach
    from wgt.wrt import core
    shipped = {p.relative_to(tmp_path / "ref" / "box") for p in Box(tmp_path / "ref").root.rglob("*") if p.is_file()}
    b = dual_box(tmp_path)
    link = {"GATEWAY_PUBKEY": "pub-gateway", "GATEWAY_HOST": "bossk.example", "PUCK_PORT": "51900"}
    assert b.step("link", **link)[0] == 0 and b.step("jump", "main")[0] == 0
    assert b.router("sync", TUNNELS=f"@@@ wg_dengar_wp dengar.warp.r1\n{ROUTER_CONF}")[0] == 0
    placed = [reach.EXIT_SCRIPT, reach.PORT_SCRIPT, reach.GATEWAY_SCRIPT, core.HELPER, core.PORT_HELPER,
              *(r for _, r, _ in reach.LUCI_FILES), *(r for _, r, _ in core.LUCI_FILES)]
    for p in placed:
        b.write(p[1:], "placed\n")
    b.write("etc/tunnel-puck/off/bossk", "clients\n")
    patterns = kept_patterns(b)
    left = sorted(f"/{p.relative_to(b.root)}" for p in b.root.rglob("*")
                  if (p.is_file() or p.is_symlink()) and p.relative_to(b.root) not in shipped
                  and p.relative_to(b.root).parts[0] in ("etc", "usr", "www", "lib")
                  and p.relative_to(b.root).parts[:2] != ("etc", "config"))
    assert left and [f for f in left if not is_kept(f, patterns)] == []
    assert "/lib/upgrade/keep.d/tunnel-puck" in patterns and "/lib/upgrade/keep.d/wrt" in patterns


def test_undo_takes_its_keep_list_away(puck):
    gw_puck(puck)
    puck.write("lib/upgrade/keep.d/tunnel-puck", "/etc/wireguard/\n")
    puck.write("etc/tunnel-puck/dns", "off\n")
    assert puck.step("undo")[0] == 0
    assert not (puck.root / "lib/upgrade/keep.d/tunnel-puck").exists()
    assert puck.file("etc/tunnel-puck/dns") is None


# --- a Pi's Wi-Fi (puck-debian.sh): keyfiles and what NetworkManager says, with a fake nmcli ---

NMCLI = r'''#!/bin/sh
# connection show [--active]: as nmcli -t -e no prints the fields asked for, from files the
# test writes (TYPE:DEVICE:NAME rows; DEVICE:NAME for the active ones); reload: nothing.
case "$*" in
    *"--active"*) cat "$OWRT_ROOT/nm-active" 2>/dev/null ;;
    *"connection show"*) cat "$OWRT_ROOT/nm-all" 2>/dev/null ;;
esac
exit 0
'''


def pi_wifi(puck: Puck, commands: str, **settings: str):
    (puck.bin / "nmcli").write_text(NMCLI)
    (puck.bin / "nmcli").chmod(0o755)
    text = puck.script({**SETTINGS, **settings}, TPK / "ids.sh", TPK / "puck-lib.sh", TPK / "puck-debian.sh")
    return puck._run([*SHELL, "-s"], stdin=text + rooted(commands, puck.root))


def test_a_pis_wifi_keeps_odd_names_and_passwords_as_typed(puck):
    """NetworkManager's keyfiles read a backslash as an escape and strip a leading space: both
    are written escaped and read back as typed. A name with a colon ("Cafe: Guest") is seen as
    connected (nmcli -t would write it "Cafe\\: Guest"). Two names that clean to one file name
    ("Cafe 1", "Cafe!1") get a file each."""
    puck.write("nm-active", "phy0-sta0:Cafe: Guest\n")
    wifi_list = "Cafe: Guest::pass\\word12\n Lead::  spaced-pw\nCafe 1::password-one\n!Cafe!1::password-two"
    rc, out, err = pi_wifi(puck, "target_wifi_sync\ntarget_wifi_export\n", WIFI_LIST=wifi_list)
    assert rc == 0, err
    rows = out.splitlines()
    assert "WIFI\t1\t1\tCafe: Guest::pass\\word12" in rows, out
    assert "WIFI\t1\t0\t Lead::  spaced-pw" in rows, out
    assert "WIFI\t1\t0\tCafe 1::password-one" in rows and "WIFI\t0\t0\tCafe!1::password-two" in rows, out
    files = sorted(p.name for p in (puck.root / "etc/NetworkManager/system-connections").iterdir())
    assert len(files) == 4 and all(p.startswith("tunnel-puck-") for p in files), files
    lead = next(p for p in (puck.root / "etc/NetworkManager/system-connections").iterdir() if "_Lead" in p.name)
    assert "id=\\sLead\n" in lead.read_text() and "psk=\\s spaced-pw\n" in lead.read_text()
    guest = next(p for p in (puck.root / "etc/NetworkManager/system-connections").iterdir() if "Guest" in p.name)
    assert "psk=pass\\\\word12\n" in guest.read_text()     # doubled on disk, in any awk (not only BSD's)


def test_a_pis_saved_wifi_whose_name_ends_in_a_colon_is_listed_and_removed_by_it(puck):
    """read's IFS=: split dropped a name's trailing ":": "Cafe:" listed as "Cafe", and wifi
    remove Cafe: found nothing (nor guarded it while it was the uplink)."""
    puck.write("nm-all", "802-11-wireless::Cafe:\n802-11-wireless:phy0-sta0:Home\n")
    rc, out, err = pi_wifi(puck, "target_wifi_list\n")
    assert rc == 0, err
    assert "  Cafe:\n" in out, out
    rc, _, err = pi_wifi(puck, "target_wifi_remove\n", WIFI_SSID="Cafe:")
    assert rc == 0 and "removed Wi-Fi 'Cafe:'" in err, err


# --- pucknet on a Pi (puck-debian.sh): admin reach only, from wg-quick ---

def test_a_pi_gets_pucknet_with_its_address_only_and_nothing_forwarded(puck):
    import base64
    import sys
    sys.path.insert(0, str(TPK.parent.parent.parent))
    from wgt.ctl import pucknet
    f = pucknet.Fleet(base64.b64encode(bytes(32)).decode(),
                      slots={"fruit": pucknet.Slot(1), "puck1": pucknet.Slot(2, map=False)})
    sent = pucknet.settings(f, "puck1", str(TPK.parent.parent.parent))
    for name in ("systemctl", "journalctl"):
        (puck.bin / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "$OWRT_ROOT/calls.log"\n')
        (puck.bin / name).chmod(0o755)
    puck.write("usr/local/sbin/pucknet", "#!/bin/sh\n", 0o755)
    (puck.root / "etc/NetworkManager/dispatcher.d").mkdir(parents=True)
    text = puck.script({**SETTINGS, **sent}, TPK / "ids.sh", TPK / "puck-lib.sh", TPK / "puck-debian.sh")
    rc, _, err = puck._run([*SHELL, "-s"], stdin=text + "target_pucknet\n")
    assert rc == 0, err
    conf = puck.wg("pucknet.conf")
    assert f"PrivateKey = {pucknet.private_key(f, 2)}" in conf and "Address = 10.102.0.2/32" in conf
    assert "ListenPort = 52100" in conf
    assert "iptables -I FORWARD -i %i -j DROP; iptables -I FORWARD -o %i -j DROP" in conf
    assert "ip route replace unreachable 10.102.0.0/16" in conf
    assert "/usr/local/sbin/pucknet rejoin </dev/null >/dev/null 2>&1 &\n" in conf    # a restart rejoins
    assert f"PublicKey = {pucknet.slot_public_key(f, 1)}" in conf and "AllowedIPs = 10.102.0.1/32,10.102.1.0/24" in conf
    assert oct((puck.root / "etc/wireguard/pucknet.conf").stat().st_mode & 0o777) == "0o600"
    assert "pucknet join" in puck.file("etc/NetworkManager/dispatcher.d/91-pucknet")
    unit = puck.file("etc/systemd/system/pucknet-watch.service")
    assert "/usr/local/sbin/pucknet watch" in unit and "Restart=always" in unit
    assert "systemctl enable -q pucknet-watch.service" in puck.calls()
    assert "systemctl restart pucknet-watch.service" in puck.calls()
    assert "systemctl restart wg-quick@pucknet" in puck.calls()
    rc, _, err = puck._run([*SHELL, "-s"], stdin=text + "target_undo\n")
    assert rc == 0, err
    for p in ("etc/wireguard/pucknet.conf", "etc/pucknet", "usr/local/sbin/pucknet",
              "etc/NetworkManager/dispatcher.d/91-pucknet", "etc/systemd/system/pucknet-watch.service"):
        assert not (puck.root / p).exists(), p


@pytest.mark.parametrize("interface,action,said", [
    ("eth0", "up", "join eth0 192.168.100.1"), ("wlan0", "down", "down wlan0"),
    ("pucknet", "up", None), ("wgpk_bossk", "up", None), ("eth0", "pre-up", None)])
def test_a_pis_dispatcher_joins_through_an_uplink_only(puck, interface, action, said):
    body = rooted(hook("puck-debian.sh", "PN_DISPATCHER"), puck.root)
    d = puck.write("etc/NetworkManager/dispatcher.d/91-pucknet", body, 0o755)
    puck.write("usr/local/sbin/pucknet", '#!/bin/sh\necho "pucknet $*" >> "$OWRT_ROOT/calls.log"\n', 0o755)
    puck.state(route="default via 192.168.100.1 dev eth0\n")
    assert puck._run([*SHELL, str(d), interface, action])[0] == 0
    import time
    for _ in range(300):                    # detached: up to 30s under the full suite's load
        if said is None or any(c.startswith("pucknet ") for c in puck.calls()):
            break
        time.sleep(0.1)
    got = [c[len("pucknet "):] for c in puck.calls() if c.startswith("pucknet ")]
    assert got == ([said] if said else [])
