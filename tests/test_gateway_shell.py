"""The shell that runs on a box, under set -eu with stand-ins for the commands it calls (ip,
iptables, nft), with the box's shell (the OpenWrt harness's: BusyBox sh, else dash): the
exits' rules (exit-openwrt.sh, exit-debian.sh), and what `wgt gateway link` writes for
wg-quick and systemd to run on a gateway (its hooks and kill switch, as the golden files
pin them: tests/test_gateway.py holds wgt gateway to those files byte for byte)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from conftest import golden
from openwrt.harness import IPTABLES_FAKE, SHELL, TPK

EXIT_OPENWRT = (TPK / "exit-openwrt.sh").read_text()

NFT_FAKE = r"""
nft() {
    case "$1 $2" in
        "list table") [ -n "${HAVE_TABLE:-}" ] ;;
        "list chain") [ "$5" = input ] && printf '%s\n' "${INPUT_CHAIN:-}"; return 0 ;;
        "-f -") echo "--- transaction"; cat ;;
        *) echo "nft $*" ;;
    esac
}
"""


def nft_base(tmp_path: Path, **env: str) -> str:
    # Run from a folder holding files named like the patterns: nothing may glob them.
    for name in ("wgpke_x", "wgpka_x", "wgpkl_x"):
        (tmp_path / name).write_text("")
    script = ("set -eu\n" + NFT_FAKE + EXIT_OPENWRT + "\n"
              + "".join(f"{k}='{v}'\n" for k, v in env.items()) + "nft_base\n")
    r = subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_new_table_drops_an_exit_without_its_input_chain_from_the_start(tmp_path: Path):
    """H2: what reaches the puck from a wgpke_/wgpka_/wgpkl_ interface not yet in @inputs is
    dropped, in the same transaction as the table. The link, wgpk_<gateway>, isn't."""
    out = nft_base(tmp_path)
    lines = out.split("--- transaction\n", 1)[1].splitlines()
    i = lines.index("add rule inet tunnel_puck input iifname vmap @inputs")
    assert lines[i + 1:i + 4] == [f'add rule inet tunnel_puck input iifname "{p}_*" drop'
                                  for p in ("wgpke", "wgpka", "wgpkl")]
    assert not any('input iifname "wgpk*"' in x or 'input iifname "wgpk_' in x for x in lines)


def test_a_table_from_before_gets_the_input_drops_once(tmp_path: Path):
    old = nft_base(tmp_path, HAVE_TABLE="1", INPUT_CHAIN="iifname vmap @inputs")
    assert [x for x in old.splitlines() if "input iifname" in x and "drop" in x] == [
        f'nft add rule inet tunnel_puck input iifname {p}_* drop' for p in ("wgpke", "wgpka", "wgpkl")]
    have = "\n".join(["iifname vmap @inputs"] + [f'iifname "{p}_*" drop' for p in ("wgpke", "wgpka", "wgpkl")])
    again = nft_base(tmp_path, HAVE_TABLE="1", INPUT_CHAIN=have)
    assert not [x for x in again.splitlines() if "input iifname" in x]


EXIT_DEBIAN = (TPK / "exit-debian.sh").read_text()

def debian_exit(tmp_path: Path, *calls: str) -> dict:
    """exit-debian.sh's functions run under set -eu with the stand-in iptables; the rules after."""
    import json
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "iptables").write_text(IPTABLES_FAKE)
    (bin_ / "iptables").chmod(0o755)
    state = tmp_path / "ipt.json"
    script = (f"set -eu\nPRIVATE=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16\nSTATE={tmp_path}/tunnel-puck-exit\n"
              + EXIT_DEBIAN + "\n"
              + "\n".join(calls) + "\n")
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", IPT_STATE=str(state))
    r = subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return json.loads(state.read_text()) if state.exists() else {}


# rules_up <interface> <uplink> <mode> <LAN accept or -> <map or -> <the LAN's /24 or -> <own address or ->
EGRESS = "rules_up wgpke_bossk eth0 egress - - - -"
LINK = "rules_up wgpk_bossk eth0 egress - - - 10.99.0.10"
LAN_ONLY = "rules_up wgpkl_bossk eth0 lan 192.168.7.0/24 10.100.0.0/24 192.168.7.0/24 -"


def test_debian_exit_drops_what_reaches_the_puck_after_the_accepts(tmp_path: Path):
    """H2 (review 1795931347): INPUT on an exit: replies, then (on the link) its own address,
    then a drop, in that order: what isn't allowed never reaches the puck itself."""
    db = debian_exit(tmp_path, LINK)
    assert db["filter"]["INPUT"] == [
        "-i wgpk_bossk -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-i wgpk_bossk -d 10.99.0.10 -j ACCEPT",
        "-i wgpk_bossk -j DROP",
    ]
    other = tmp_path / "egress"
    other.mkdir()
    db = debian_exit(other, EGRESS)
    assert db["filter"]["INPUT"][-1] == "-i wgpke_bossk -j DROP"
    assert not any("-d " in r for r in db["filter"]["INPUT"])       # an exit with no own address


def test_debian_egress_exit_forwards_out_the_uplink_but_never_to_private_ranges(tmp_path: Path):
    db = debian_exit(tmp_path, EGRESS)
    fwd = db["filter"]["FORWARD"]
    assert fwd[0] == "-i wgpke_bossk -d 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16 -j DROP"   # first
    assert "-i wgpke_bossk -o eth0 -j ACCEPT" in fwd
    assert fwd.index("-i wgpke_bossk -o eth0 -j ACCEPT") > 0
    assert db["nat"]["POSTROUTING"] == ["-o eth0 -j MASQUERADE"]
    assert "PREROUTING" not in db.get("nat", {})                         # no LAN map on egress


def test_debian_lan_only_exit_reaches_only_its_lan_through_the_map(tmp_path: Path):
    """lan: everything from the interface dropped but the LAN, which sits above the drop;
    the map's NETMAP turns 10.100.n onto the LAN's /24 before routing."""
    db = debian_exit(tmp_path, LAN_ONLY)
    fwd = db["filter"]["FORWARD"]
    lan, drop = "-i wgpkl_bossk -o eth0 -d 192.168.7.0/24 -j ACCEPT", "-i wgpkl_bossk -j DROP"
    assert fwd.index(lan) < fwd.index(drop)
    assert "-i wgpkl_bossk -o eth0 -j ACCEPT" not in fwd                 # no way out but the LAN
    assert db["nat"]["PREROUTING"] == ["-i wgpkl_bossk -d 10.100.0.0/24 -j NETMAP --to 192.168.7.0/24"]


def test_debian_exit_up_twice_adds_nothing_and_down_takes_it_all_away_twice(tmp_path: Path):
    """rules_up again is a no-op (each rule checked first); rules_down removes every rule it
    added (the uplink's MASQUERADE too: no other exit's state names eth0), and a second
    rules_down (or one for an exit that never came up) is no error."""
    once = debian_exit(tmp_path, LAN_ONLY)
    assert debian_exit(tmp_path, LAN_ONLY) == once                       # same state file: no duplicates
    down = LAN_ONLY.replace("rules_up", "rules_down")
    after = debian_exit(tmp_path, down, down)
    assert all(not rules for table in after.values() for rules in table.values()), after


def test_debian_exit_down_keeps_the_masquerade_another_exits_state_names(tmp_path: Path):
    (tmp_path / "tunnel-puck-exit.wgpke_bossk").write_text("eth0 - egress - -\n")
    after = debian_exit(tmp_path, LAN_ONLY, LAN_ONLY.replace("rules_up", "rules_down"))
    assert after["nat"]["POSTROUTING"] == ["-o eth0 -j MASQUERADE"]


# A stand-in ip: rules kept in a JSON file ("rule add" / "rule del", -6 apart; a del that
# matches nothing exits 2, as ip does), routes and the rest only logged.
IP_FAKE = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ["IP_STATE"]
db = json.load(open(state)) if os.path.exists(state) else {"4": [], "6": [], "log": []}
a = sys.argv[1:]
fam = "4"
if a[:1] == ["-6"]:
    fam, a = "6", a[1:]
db["log"].append(" ".join(sys.argv[1:]))
if a[:2] == ["rule", "add"]:
    db[fam].append(" ".join(a[2:]))
elif a[:2] == ["rule", "del"]:
    spec = " ".join(a[2:])
    if spec not in db[fam]:
        json.dump(db, open(state, "w")); sys.exit(2)
    db[fam].remove(spec)
json.dump(db, open(state, "w"))
'''

def gateway_env(tmp_path: Path) -> dict:
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, text in (("iptables", IPTABLES_FAKE), ("ip", IP_FAKE), ("systemctl", "#!/bin/sh\nexit 0\n"),
                       ("wg", "#!/bin/sh\nexit 0\n")):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    return dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", IPT_STATE=str(tmp_path / "ipt.json"),
                IP_STATE=str(tmp_path / "ip.json"))


def link_conf(case: str = "tpk") -> str:
    return golden(f"gateway/{case}", "etc__wireguard__wgpk_puck1.conf")


def hooks(conf: str, kind: str, link: str = "wgpk_puck1") -> list:
    return [line.split(" = ", 1)[1].replace("%i", link) for line in conf.splitlines() if line.startswith(kind + " = ")]


def run_hooks(tmp_path: Path, lines: list) -> None:
    """Each hook as wg-quick runs it: its own sh -c, under set -e."""
    env = gateway_env(tmp_path)
    for line in lines:
        r = subprocess.run([*SHELL, "-c", "set -e\n" + line], capture_output=True, text=True, env=env)
        assert r.returncode == 0, (line, r.stderr)


def test_every_link_postdown_tolerates_a_rule_already_gone():
    """H3 (review 1795931347): wg-quick runs the hooks under set -e: a PostDown that fails (its
    rule already gone) would skip the rest, leaving the link half torn down."""
    downs = hooks(link_conf(), "PostDown")
    assert downs and all(d.rstrip().endswith("|| true") for d in downs), [d for d in downs if "|| true" not in d]


def test_link_postup_keeps_clients_off_the_puck_but_dns_and_ping(tmp_path: Path):
    """The PostUps, run in order: the puck's own address takes only DNS and ping from the
    clients (those ACCEPTs above its DROP, which is above the general ACCEPT into the link);
    each client's DNS is redirected to the puck; and every PostDown takes it all away."""
    import json
    conf = link_conf()
    run_hooks(tmp_path, [h for h in hooks(conf, "PostUp") if "iptables" in h or h.startswith("ip ")])
    db = json.loads((tmp_path / "ipt.json").read_text())
    fwd = db["filter"]["FORWARD"]
    drop = "-i wg0 -o wgpk_puck1 -d 10.99.0.10 -j DROP"
    for allowed in ("-p udp --dport 53 -j ACCEPT", "-p tcp --dport 53 -j ACCEPT",
                    "-p icmp --icmp-type echo-request -j ACCEPT"):
        assert fwd.index(f"-i wg0 -o wgpk_puck1 -d 10.99.0.10 {allowed}") < fwd.index(drop)
    assert fwd.index(drop) < fwd.index("-i wg0 -o wgpk_puck1 -j ACCEPT")
    dnat = db["nat"]["PREROUTING"]
    for ip in ("10.20.30.5", "10.20.30.9"):
        for proto in ("udp", "tcp"):
            assert f"-i wg0 -s {ip} -p {proto} --dport 53 -j DNAT --to-destination 10.99.0.10" in dnat
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert sorted(ipdb["4"]) == ["iif wg0 from 10.20.30.5 lookup 262 priority 904",
                                 "iif wg0 from 10.20.30.9 lookup 262 priority 904"]
    run_hooks(tmp_path, [h for h in hooks(conf, "PostDown") if "iptables" in h or h.startswith("ip ")])
    after = json.loads((tmp_path / "ipt.json").read_text())
    assert all(not rules for table in after.values() for rules in table.values()), after
    assert json.loads((tmp_path / "ip.json").read_text())["4"] == []


def test_a_disabled_link_routes_no_client():
    conf = link_conf("tpk-disabled")
    assert "10.20.30.5" not in "\n".join(hooks(conf, "PostUp"))


def test_the_kill_switch_blocks_each_client_and_down_lifts_it_twice_over(tmp_path: Path):
    """The kill switch, outside the link: up makes each client (and its IPv6) unreachable at
    PRIO_KILL, so a link that's down leaves them nothing, never the gateway's own IP; down
    lifts the blocks, and a second down (or one after a reboot) is no error."""
    import json
    kill = tmp_path / "tunnel-puck-killswitch-puck1"
    kill.write_text(golden("gateway/tpk-ipv6", "usr__local__sbin__tunnel-puck-killswitch-puck1"))
    kill.chmod(0o755)
    env = gateway_env(tmp_path)
    r = subprocess.run([str(kill), "up"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert ipdb["4"] == ["iif wg0 from 10.20.30.5 unreachable priority 905"]
    assert ipdb["6"] == ["iif wg0 from fd00:20:30::5 unreachable priority 905"]
    for _ in range(2):
        r = subprocess.run([str(kill), "down"], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert ipdb["4"] == [] and ipdb["6"] == []
