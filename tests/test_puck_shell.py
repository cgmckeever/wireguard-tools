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

    def __init__(self, tmp: Path):
        super().__init__(tmp)
        (self.root / "etc/wireguard").mkdir(parents=True, exist_ok=True)
        (self.root / "run").mkdir(exist_ok=True)
        self.bin = tmp / "bin"
        self.bin.mkdir(exist_ok=True)
        for name, text in (("sed", SED_SHIM), ("iptables", IPTABLES_FAKE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.write(EXIT[1:], '#!/bin/sh\necho "exit $*" >> "$OWRT_ROOT/calls.log"\n'
                             'case "$1" in lan) echo 192.168.7.0/24 ;; uplink) echo phy0-sta0 ;; esac\n', 0o755)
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
    rc, _, err = puck.step("mode", "wgpke_bossk", "everything")
    assert rc == 1 and "mode <interface> [egress|egress+lan]" in err
    rc, _, err = puck.step("mode", "wgpk_bossk", "egress")
    assert rc == 1 and "has no exit" in err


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
    assert "phy0-sta0" not in after.replace('"-o phy0-sta0 -j MASQUERADE"', "")     # the shared NAT rule stays
    assert "-i wgpka_bossk -o eth1 -d 192.168.50.7/24 -j ACCEPT" in after
    assert rules(puck)["nat"]["PREROUTING"] == ["-i wgpka_bossk -d 10.100.2.0/24 -j NETMAP --to 192.168.50.0/24"]
    assert puck.file("run/tunnel-puck-exit.wgpka_bossk").split() == ["eth1", "192.168.50.7/24", "egress+lan",
                                                                    "10.100.2.0/24", "-"]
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
