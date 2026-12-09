"""What tunnel-puck's exits put on a puck, pinned (review 1795999646 L1): tunnel-puck-exit with
each target's rules (exit-debian.sh: iptables, exit-openwrt.sh: nft) for every mode, a jump
and the link, up, up again, after a move to another uplink (refresh) and down, under
tests/golden/exit/<target>-<case>.txt; and puck.sh jump's files for each jump. Recorded from
the scripts as they decide on the puck: their inputs are what the puck has at that moment
(the uplink, its subnet, the link's own address), read when wg-quick or the network-change
hook runs them, with no tpk-ctl there. UPDATE_GOLDEN=1 rewrites them: read the diff."""

from __future__ import annotations

import json
import os
import re

import pytest
from conftest import GOLDEN, assert_golden
from openwrt.harness import SHELL, TPK, rooted
from test_puck_shell import EXIT, Puck

CASES = {                                 # interface, mode and map as its PostUp line gives them
    "egress": ("wgpke_bossk", "egress", ""),
    "egress-lan": ("wgpka_bossk", "egress+lan", "10.100.2.0/24"),
    "lan": ("wgpkl_bossk", "lan", "10.100.2.0/24"),
    "link": ("wgpk_bossk", "egress", ""),
    "puck": ("wgpkp_bossk", "puck", "192.168.101.0/24"),     # the puck's own LAN (OpenWrt: a Pi has none)
}


def installed(puck: Puck, target: str):
    text = (TPK / "tunnel-puck-exit").read_text().replace("# @rules@\n", (TPK / f"exit-{target}.sh").read_text(), 1)
    return puck.write(EXIT[1:], rooted(text, puck.root), 0o755)


def snapshot(puck: Puck, target: str, since: int) -> str:
    """The rules now (iptables: every table and chain; nft: what each transaction said and the
    other nft calls since <since>) and the exit's state files."""
    if target == "debian":
        p = puck.root / "ipt.json"
        db = json.loads(p.read_text()) if p.exists() else {}
        body = "".join(f"{t} {c}: {r}\n" for t in sorted(db) for c in sorted(db[t]) for r in db[t][c])
    else:
        calls = [c for c in puck.calls()[since:] if c.startswith("nft ")]
        body = "".join(c + "\n" for c in calls) + "--- nft -f\n" + (puck.file("nft.in") or "")
        (puck.root / "nft.in").write_text("")
    state = "".join(f"{p.name}: {p.read_text()}" for p in sorted((puck.root / "run").glob("tunnel-puck-exit.*"))
                    if not p.name.endswith(".lock"))
    return body + "--- state\n" + state


@pytest.mark.parametrize("target", ["debian", "openwrt"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_an_exit_puts_what_the_golden_says(target, case, tmp_path):
    if (target, case) == ("debian", "puck"):
        pytest.skip("a Pi has no LAN of its own: test_a_puck_exit_on_a_pi_reaches_nothing")
    ifc, mode, lanmap = CASES[case]
    puck = Puck(tmp_path)
    script = installed(puck, target)
    args = [mode] + ([lanmap] if lanmap else [])
    puck.write(f"etc/wireguard/{ifc}.conf", f"[Interface]\nPostUp = {script} up %i {' '.join(args)}\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", l3_lan="br-lan",
               **{"addr_phy0-sta0": "192.168.3.2/24", f"addr_{ifc}": "10.99.0.10/30", "addr_br-lan": "10.20.30.1/24"})
    puck.up(ifc)
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    out = []
    for title, argv, change in (("up", ["up", ifc, *args], None), ("up again", ["up", ifc, *args], None),
                                ("refresh, on eth1 now", ["refresh"], {"route": "default via 192.168.50.1 dev eth1\n",
                                                                       "addr_eth1": "192.168.50.7/24"}),
                                ("down", ["down", ifc], None)):
        if change:
            puck.state(**change)
        mark = len(puck.calls())
        rc, _, err = run(*argv)
        assert rc == 0, err
        out.append(f"=== {title}\n{snapshot(puck, target, mark)}")
    os.makedirs(os.path.join(GOLDEN, "exit"), exist_ok=True)
    assert_golden("exit", f"{target}-{case}.txt", "".join(out).replace(str(puck.root), "<puck>"))


def nat_masquerades(puck: Puck) -> list:
    p = puck.root / "ipt.json"
    db = json.loads(p.read_text()) if p.exists() else {}
    return [r for r in db.get("nat", {}).get("POSTROUTING", []) if "MASQUERADE" in r]


def debian_exits(tmp_path, *ifcs):
    """A Debian puck with egress exits <ifcs> up on phy0-sta0, and a runner for its exit script."""
    puck = Puck(tmp_path)
    script = installed(puck, "debian")
    for ifc in ifcs:
        puck.write(f"etc/wireguard/{ifc}.conf", f"[Interface]\nPostUp = {script} up %i egress\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24"})
    puck.up(*ifcs)

    def run(*argv):
        rc, _, err = puck._run([*SHELL, str(script), *argv])
        assert rc == 0, err
    return puck, run


def move(puck: Puck, dev: str, net: int):
    puck.state(route=f"default via 192.168.{net}.1 dev {dev}\n", **{f"addr_{dev}": f"192.168.{net}.7/24"})


def test_two_moves_leave_one_masquerade_for_the_uplink_now(tmp_path):
    """review 1796012915 H1: a puck that roams holds the NAT rule of the network it's on, and only that."""
    puck, run = debian_exits(tmp_path, "wgpke_bossk")
    run("up", "wgpke_bossk", "egress")
    move(puck, "eth1", 50)
    run("refresh")
    move(puck, "wlan1", 60)
    run("refresh")
    assert nat_masquerades(puck) == ["-o wlan1 -j MASQUERADE"]
    move(puck, "phy0-sta0", 3)                                   # and back where it began
    run("refresh")
    assert nat_masquerades(puck) == ["-o phy0-sta0 -j MASQUERADE"]
    run("down", "wgpke_bossk")
    assert nat_masquerades(puck) == []


def test_a_shared_uplinks_nat_stays_while_another_exit_uses_it(tmp_path):
    puck, run = debian_exits(tmp_path, "wgpke_bossk", "wgpk_bossk")
    run("up", "wgpke_bossk", "egress")
    run("up", "wgpk_bossk", "egress")
    run("down", "wgpke_bossk")
    (puck.root / "state" / "up" / "wgpke_bossk").unlink()       # wg-quick took it down
    assert nat_masquerades(puck) == ["-o phy0-sta0 -j MASQUERADE"]
    move(puck, "eth1", 50)
    run("refresh")                                               # the one left moves: the old rule goes
    assert nat_masquerades(puck) == ["-o eth1 -j MASQUERADE"]
    run("down", "wgpk_bossk")
    assert nat_masquerades(puck) == []


def keyless(text: str) -> str:
    return re.sub(r"(PrivateKey|PublicKey) = \S+", r"\1 = <key>", text)


@pytest.mark.parametrize("jump", ["main", "lan", "lanonly"])
def test_a_jump_is_made_as_the_golden_says(jump, tmp_path):
    puck = Puck(tmp_path)
    rc, out, err = puck.step("jump", jump)
    assert rc == 0, err
    files = sorted((puck.root / "etc/wireguard").glob("*.conf"))
    text = f"--- stdout\n{out}" + "".join(
        f"--- {oct(p.stat().st_mode & 0o777)} {p.relative_to(puck.root)}\n{keyless(p.read_text())}" for p in files)
    os.makedirs(os.path.join(GOLDEN, "exit"), exist_ok=True)
    assert_golden("exit", f"jump-{jump}.txt", text.replace(str(puck.root), "<puck>"))


def test_a_puck_exit_on_a_pi_reaches_nothing(tmp_path):
    """A Pi is a guest on the friend's LAN, with none of its own: the puck mode's exit fails
    (wg-quick then takes the interface down), and forwards nothing."""
    puck = Puck(tmp_path)
    script = installed(puck, "debian")
    puck.state(route="default via 192.168.3.1 dev eth0\n", addr_eth0="192.168.3.2/24")
    rc, _, err = puck._run([*SHELL, str(script), "up", "wgpkp_bossk", "puck", "192.168.101.0/24"])
    assert rc == 1 and "no LAN of the puck's own" in err
    assert not (puck.root / "ipt.json").exists() or "wgpkp_bossk" not in (puck.root / "ipt.json").read_text()


def dns_puck(tmp_path, target: str):
    """One egress jump up through tunnel-puck-exit, on <target>; its runner."""
    puck = Puck(tmp_path)
    script = installed(puck, target)
    puck.write("etc/wireguard/wgpke_bossk.conf", f"[Interface]\nPostUp = {script} up %i egress\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n",
               **{"addr_phy0-sta0": "192.168.3.2/24", "addr_wgpke_bossk": "10.98.1.1/30"})
    puck.up("wgpke_bossk")
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    assert run("up", "wgpke_bossk", "egress")[0] == 0
    return puck, run


def test_puck_dns_on_by_default_and_switched_both_ways_moving_the_exits_up(tmp_path):
    """OpenWrt: an internet jump's DNS is answered by the puck (Puck DNS) unless off; dns <word>
    keeps it in /etc/tunnel-puck/dns and moves every exit that's up to it (refresh)."""
    puck, run = dns_puck(tmp_path, "openwrt")
    state = lambda: puck.file("run/tunnel-puck-exit.wgpke_bossk").split()[-1]      # noqa: E731
    assert run("dns")[1] == "DNS=on\n" and state() == "on"
    # On: a lookup still forwarded (begun before) is rejected, so the device asks anew.
    assert "x_wgpke_bossk meta l4proto { tcp, udp } th dport 53 reject" in puck.file("nft.in")
    (puck.root / "nft.in").write_text("")
    rc, out, err = run("dns", "off")
    assert rc == 0 and out == "DNS=off\n", err
    assert puck.file("etc/tunnel-puck/dns") == "off\n" and state() == "off"
    assert "nft delete chain inet tunnel_puck d_wgpke_bossk" in puck.calls()
    # Off: nothing rejected; the puck still answers what was redirected before.
    rules = puck.file("nft.in")
    assert "dport 53 reject" not in rules and "i_wgpke_bossk meta l4proto { tcp, udp } th dport 53 accept" in rules
    rc, out, _ = run("dns", "on")
    assert out == "DNS=on\n" and state() == "on"
    assert "nft add element inet tunnel_puck dnsmaps { wgpke_bossk : jump d_wgpke_bossk }" in puck.calls()
    assert run("dns", "maybe")[0] == 2


def test_a_pi_puck_leaves_dns_as_the_device_asked(tmp_path):
    puck, run = dns_puck(tmp_path, "debian")
    assert run("dns")[1] == "DNS=off\n"
    rc, _, err = run("dns", "on")
    assert rc == 1 and "OpenWrt's" in err and puck.file("etc/tunnel-puck/dns") is None
