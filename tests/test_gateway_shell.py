"""gateway.sh's functions under set -eu, as it runs them on a server: each test pulls one
function out of the script and runs it with stand-ins for the commands it calls (ip,
iptables), with the box's shell (the OpenWrt harness's: BusyBox sh, else dash)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from openwrt.harness import SHELL, TPK

GATEWAY = (TPK / "gateway.sh").read_text()


def func(name: str) -> str:
    """<name>'s definition in gateway.sh: a one-line one, or from `name() {` to its `}`."""
    m = re.search(rf"^{name}\(\) \{{.*?\}}$" if f"\n{name}() {{ " in GATEWAY else rf"^{name}\(\) \{{\n.*?^\}}$",
                  GATEWAY, re.M | re.S)
    assert m, name
    return m.group(0)


def run(body: str, *funcs: str) -> subprocess.CompletedProcess:
    script = "set -eu\n" + "\n".join(func(f) for f in funcs) + "\n" + body
    return subprocess.run([*SHELL, "-c", script], capture_output=True, text=True)


def test_prune_goes_on_when_the_last_rule_del_fails(tmp_path: Path):
    """M5: a del that failed on the loop's last pass (the rule already gone) ended prune under
    set -e in dash (Debian's sh: the loop is a pipeline's last part), before the DNS
    redirects were looked at."""
    stubs = r"""
log() { printf '==> %s\n' "$*" >&2; }
ip() {
    if [ "$1 $2" = "rule show" ]; then
        printf '21000:\tfrom 10.0.0.9 iif wg0 lookup 5\n21000:\tfrom 10.0.0.8 iif wg0 lookup 5\n'
    elif [ "$1 $2" = "rule del" ]; then
        [ "$6" != 10.0.0.8 ]                     # already gone
    fi
}
iptables() {
    if [ "$3" = -S ]; then
        echo "-A PREROUTING -s 10.0.0.7/32 -i wg0 -p udp -m udp --dport 53 -j DNAT --to-destination 10.99.0.1"
    else
        echo "IPT $*" >&2
    fi
}
ip6tables() { return 1; }
WG_IF=wg0 PRIO_ROUTE=21000 PRIO_KILL=21001 PUCK_LINK=10.99.0.1 CLIENT_IPS="" CLIENT_IP6S="" TPK_DISABLED=no
prune
echo END
"""
    r = run(stubs, "listed", "prune")
    assert r.returncode == 0, r.stderr
    assert "removed rule 21000 for 10.0.0.9" in r.stderr and "for 10.0.0.8" not in r.stderr
    assert "IPT -t nat -D PREROUTING -s 10.0.0.7/32" in r.stderr and "removed the DNS redirect for 10.0.0.7" in r.stderr
    assert r.stdout == "END\n"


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

# A stand-in iptables: real rule lists per table and chain, in a JSON file, with -C (exit 1
# when absent), -I (to the top), -A (to the end) and -D (the first match, exit 1 when absent),
# so the order rules_up leaves, and what rules_down leaves behind, can be read back.
IPTABLES_FAKE = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ["IPT_STATE"]
db = json.load(open(state)) if os.path.exists(state) else {}
a = [x for x in sys.argv[1:] if x != "-w"]
table = "filter"
if a[:1] == ["-t"]:
    table, a = a[1], a[2:]
op, chain, rule = a[0], a[1], " ".join(a[2:])
rules = db.setdefault(table, {}).setdefault(chain, [])
if op == "-C":
    sys.exit(0 if rule in rules else 1)
if op == "-I":
    rules.insert(0, rule)
elif op == "-A":
    rules.append(rule)
elif op == "-D":
    if rule not in rules:
        sys.exit(1)
    rules.remove(rule)
json.dump(db, open(state, "w"))
'''


def debian_exit(tmp_path: Path, *calls: str) -> dict:
    """exit-debian.sh's functions run under set -eu with the stand-in iptables; the rules after."""
    import json
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "iptables").write_text(IPTABLES_FAKE)
    (bin_ / "iptables").chmod(0o755)
    state = tmp_path / "ipt.json"
    script = ("set -eu\nPRIVATE=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16\n" + EXIT_DEBIAN + "\n"
              + "\n".join(calls) + "\n")
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", IPT_STATE=str(state))
    r = subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return json.loads(state.read_text()) if state.exists() else {}


# rules_up <interface> <uplink> <mode> <LAN accept or -> <map or -> <the LAN's /24 or -> <own address or ->
EGRESS = "rules_up wgpke_bossk eth0 egress - - - -"
LINK = "rules_up wgpk_bossk eth0 egress - - - 10.99.0.2"
LAN_ONLY = "rules_up wgpkl_bossk eth0 lan 192.168.7.0/24 10.100.0.0/24 192.168.7.0/24 -"


def test_debian_exit_drops_what_reaches_the_puck_after_the_accepts(tmp_path: Path):
    """H2 (review 1795931347): INPUT on an exit: replies, then (on the link) its own address,
    then a drop, in that order: what isn't allowed never reaches the puck itself."""
    db = debian_exit(tmp_path, LINK)
    assert db["filter"]["INPUT"] == [
        "-i wgpk_bossk -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-i wgpk_bossk -d 10.99.0.2 -j ACCEPT",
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
    added, and a second rules_down (or one for an exit that never came up) is no error."""
    once = debian_exit(tmp_path, LAN_ONLY)
    assert debian_exit(tmp_path, LAN_ONLY) == once                       # same state file: no duplicates
    down = LAN_ONLY.replace("rules_up", "rules_down")
    after = debian_exit(tmp_path, down, down)
    assert all(not rules for table in after.values() for chain, rules in table.items()
               if chain != "POSTROUTING"), after                           # MASQUERADE is shared: it stays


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

GATEWAY_VARS = ("WG_SUBNET='10.8.0.0/24' WG_IF=wg0 GATEWAY_LINK=10.99.0.1 PUCK_LINK=10.99.0.2 PUCK_PORT=51900 "
                "WG=/etc/wireguard LINK_IF=wgpk_puck1 TABLE=2100 PRIO_ROUTE=21000 PRIO_KILL=21001 "
                "CLIENT_IPS='10.8.0.5 10.8.0.6' CLIENT_IP6S='fd00::5' TPK_DISABLED=no PUCK_PUBKEY=PUBKEY "
                "PUCK_NAME=puck1")


def gateway_env(tmp_path: Path) -> dict:
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, text in (("iptables", IPTABLES_FAKE), ("ip", IP_FAKE), ("systemctl", "#!/bin/sh\nexit 0\n"),
                       ("wg", "#!/bin/sh\nexit 0\n")):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    return dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", IPT_STATE=str(tmp_path / "ipt.json"),
                IP_STATE=str(tmp_path / "ip.json"))


def hand_conf(tmp_path: Path, extra: str = "") -> str:
    r = run(f"{GATEWAY_VARS} {extra}\nhand_conf\n", "die", "v4", "hand_conf")
    assert r.returncode == 0, r.stderr
    return r.stdout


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
    conf = hand_conf(Path("."))
    downs = hooks(conf, "PostDown")
    assert downs and all(d.rstrip().endswith("|| true") for d in downs), [d for d in downs if "|| true" not in d]


def test_link_postup_keeps_clients_off_the_puck_but_dns_and_ping(tmp_path: Path):
    """The PostUps, run in order: the puck's own address takes only DNS and ping from the
    clients (those ACCEPTs above its DROP, which is above the general ACCEPT into the link);
    each client's DNS is redirected to the puck; and every PostDown takes it all away."""
    import json
    conf = hand_conf(tmp_path)
    run_hooks(tmp_path, [h for h in hooks(conf, "PostUp") if "iptables" in h or h.startswith("ip ")])
    db = json.loads((tmp_path / "ipt.json").read_text())
    fwd = db["filter"]["FORWARD"]
    drop = "-i wg0 -o wgpk_puck1 -d 10.99.0.2 -j DROP"
    for allowed in ("-p udp --dport 53 -j ACCEPT", "-p tcp --dport 53 -j ACCEPT",
                    "-p icmp --icmp-type echo-request -j ACCEPT"):
        assert fwd.index(f"-i wg0 -o wgpk_puck1 -d 10.99.0.2 {allowed}") < fwd.index(drop)
    assert fwd.index(drop) < fwd.index("-i wg0 -o wgpk_puck1 -j ACCEPT")
    dnat = db["nat"]["PREROUTING"]
    for ip in ("10.8.0.5", "10.8.0.6"):
        for proto in ("udp", "tcp"):
            assert f"-i wg0 -s {ip} -p {proto} --dport 53 -j DNAT --to-destination 10.99.0.2" in dnat
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert sorted(ipdb["4"]) == ["iif wg0 from 10.8.0.5 lookup 2100 priority 21000",
                                 "iif wg0 from 10.8.0.6 lookup 2100 priority 21000"]
    run_hooks(tmp_path, [h for h in hooks(conf, "PostDown") if "iptables" in h or h.startswith("ip ")])
    after = json.loads((tmp_path / "ipt.json").read_text())
    assert all(not rules for table in after.values() for rules in table.values()), after
    assert json.loads((tmp_path / "ip.json").read_text())["4"] == []


def test_a_disabled_link_routes_no_client(tmp_path: Path):
    conf = hand_conf(tmp_path, "TPK_DISABLED=yes")
    assert "# disabled:" in conf and "10.8.0.5" not in "\n".join(hooks(conf, "PostUp"))


def test_a_client_that_isnt_an_address_stops_the_config():
    r = run(f"{GATEWAY_VARS} CLIENT_IPS='10.8.0.5 not-an-ip'\nhand_conf\n", "die", "v4", "hand_conf")
    assert r.returncode == 1 and "not an IPv4 address: 'not-an-ip'" in r.stderr


def test_the_kill_switch_blocks_each_client_and_down_lifts_it_twice_over(tmp_path: Path):
    """The kill switch, outside the link: up makes each client (and its IPv6) unreachable at
    PRIO_KILL, so a link that's down leaves them nothing, never the gateway's own IP; down
    lifts the blocks, and a second down (or one after a reboot) is no error."""
    import json
    kill = tmp_path / "tunnel-puck-killswitch-puck1"
    env = gateway_env(tmp_path)
    script = ("set -eu\n" + "\n".join(func(f) for f in ("log", "die", "v4", "v6", "put", "killswitch"))
              + f"\nCHANGED=0\n{GATEWAY_VARS} KILL={kill} KILL_NAME=tunnel-puck-killswitch-puck1 "
              f"KILL_UNIT={tmp_path}/killswitch.service\nkillswitch\n")
    r = subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert sorted(ipdb["4"]) == ["iif wg0 from 10.8.0.5 unreachable priority 21001",
                                 "iif wg0 from 10.8.0.6 unreachable priority 21001"]
    assert ipdb["6"] == ["iif wg0 from fd00::5 unreachable priority 21001"]
    for _ in range(2):
        r = subprocess.run([str(kill), "down"], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
    ipdb = json.loads((tmp_path / "ip.json").read_text())
    assert ipdb["4"] == [] and ipdb["6"] == []
