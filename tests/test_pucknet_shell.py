"""The pucknet helper (appliances/pucknet/pucknet), run under the box's shell against a
WireGuard of its own here: a peer's endpoint, keepalive and last handshake kept in a JSON
file, a ping that "answers" when its peer's endpoint is the address a box is at, and a
clock that moves only when a test says so. Packets and timing are live (R.11b)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from openwrt.harness import REPO, SHELL, rooted

HELPER = REPO / "appliances" / "pucknet" / "pucknet"
NOW = 1_800_000_000

FAKE = r'''
import fcntl, json, os, sys
root = os.environ["PN_ROOT"]
st = os.path.join(root, "pn.json")
# The helper's pings run beside its sleep: one at a time here, or one's save loses another's.
lock = open(os.path.join(root, "pn.lock"), "w")
fcntl.flock(lock, fcntl.LOCK_EX)
s = json.load(open(st))
me, a = sys.argv[1], sys.argv[2:]
with open(os.path.join(root, "pn.log"), "a") as log:
    log.write(" ".join([me, *a]) + "\n")
def save():
    json.dump(s, open(st, "w"))
if me == "date":
    print(s["now"])
elif me == "sleep":
    if s.get("sleeps") == 0:                # the test's way to end watch: a sleep that fails
        sys.exit(1)
    s["now"] += int(a[0])
    if "sleeps" in s:
        s["sleeps"] -= 1
    save()
elif me == "ip":
    if a[:4] == ["-4", "route", "show", "default"]:
        print(s.get("routes", ""), end="")
    sys.exit(0 if s.get("link", True) else 1)
elif me == "ping":
    addr = a[-1]
    slot = addr.rsplit(".", 1)[1]
    for line in open(os.path.join(root, "etc/pucknet/peers")):
        w = line.split()
        if w[0] == "peer" and w[1] == slot:
            p = s["peers"].get(w[2], {})
            host = (p.get("endpoint") or ":").rsplit(":", 1)[0]
            if s.get("answers", {}).get(slot) == host:
                s["hs"][w[2]] = s["now"]
                save()
elif me == "wg":
    if a[0] == "show":
        what = a[2]
        for k, p in s["peers"].items():
            if what == "latest-handshakes":
                print(f"{k}\t{s['hs'].get(k, 0)}")
            elif what == "endpoints":
                print(f"{k}\t{p.get('endpoint') or '(none)'}")
            elif what == "persistent-keepalive":
                print(f"{k}\t{p.get('keepalive') or 'off'}")
    elif a[0] == "set":
        k, rest = a[3], a[4:]
        if rest == ["remove"]:
            s["peers"].pop(k, None)
            s["hs"].pop(k, None)
        else:
            p = s["peers"].setdefault(k, {})
            while rest:
                key, val, rest = rest[0], rest[1], rest[2:]
                p[{"persistent-keepalive": "keepalive", "allowed-ips": "allowed",
                   "preshared-key": "psk"}.get(key, key)] = val
        save()
'''


class Pn:
    def __init__(self, tmp: Path, slots=(2, 3, 4), own=1, switches="join host"):
        self.root = tmp / "box"
        (self.root / "etc/pucknet").mkdir(parents=True)
        (self.root / "var/run").mkdir(parents=True)
        self.fake = tmp / "fake.py"
        self.fake.write_text(FAKE)
        lines = [f"slot {own} map {switches}"] + [f"peer {n} key{n} 10.102.0.{n}/32,10.102.{n}.0/24" for n in slots]
        (self.root / "etc/pucknet/peers").write_text("\n".join(lines) + "\n")
        peers = {f"key{n}": {"allowed": f"10.102.0.{n}/32,10.102.{n}.0/24"} for n in slots}
        self.save({"now": NOW, "peers": peers, "hs": {}, "answers": {}})

    def state(self):
        return json.loads((self.root / "pn.json").read_text())

    def save(self, s):
        (self.root / "pn.json").write_text(json.dumps(s))

    def peer(self, n):
        return self.state()["peers"][f"key{n}"]

    def log(self):
        p = self.root / "pn.log"
        return p.read_text().splitlines() if p.exists() else []

    def run(self, *args):
        # The fake's paths through the environment: in the text, rooted() would move one
        # under /tmp (CI's temp folder) into the box, where it isn't.
        defs = "".join(f'{n}() {{ "$PN_PY" "$PN_FAKE" {n} "$@"; }}\n' for n in ("wg", "ip", "ping", "date", "sleep"))
        defs += "logger() { :; }\n"
        body = HELPER.read_text().split("\n", 1)[1]
        text = rooted(defs + body, self.root)
        r = subprocess.run([*SHELL, "-s", "--", *args], input=text, capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin", "PN_ROOT": str(self.root), "LC_ALL": "C",
                                "PN_PY": sys.executable, "PN_FAKE": str(self.fake)}, timeout=60)
        return r.returncode, r.stdout, r.stderr


def test_the_port_has_one_home_here_and_the_mac_reads_it():
    from wgt.ctl.pucknet import port
    assert port(str(REPO)) == "52100"


def test_join_keeps_the_peer_that_answers_and_lets_the_others_go(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["answers"] = {"3": "192.168.100.1"}
    b.save(s)
    rc, _, err = b.run("join", "phy0-sta0", "192.168.100.1")
    assert rc == 0, err
    assert b.peer(3)["endpoint"] == "192.168.100.1:52100" and b.peer(3)["keepalive"] == "25"
    for n in (2, 4):
        assert "endpoint" not in b.peer(n) and "keepalive" not in b.peer(n)     # put back: nothing sent to them
        assert b.peer(n)["allowed"] == f"10.102.0.{n}/32,10.102.{n}.0/24"
    assert (b.root / "var/run/pucknet/joined").read_text() == "key3 phy0-sta0\n"
    assert not (b.root / "var/run/pucknet/lock").exists()


def test_join_tries_the_dhcp_server_when_the_gateway_doesnt_answer(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["answers"] = {"2": "192.168.100.5"}
    b.save(s)
    b.run("join", "wan", "192.168.100.1", "192.168.100.5")
    assert b.peer(2)["endpoint"] == "192.168.100.5:52100" and b.peer(2)["keepalive"] == "25"
    tried = [line for line in b.log() if "endpoint" in line]
    assert "wg set pucknet peer key2 endpoint 192.168.100.1:52100" in tried
    assert "wg set pucknet peer key2 endpoint 192.168.100.5:52100" in tried


def test_join_with_no_answer_lets_every_peer_go_and_sets_no_keepalive(tmp_path):
    """A hotel: one ping per peer, the wait, then nothing towards it."""
    b = Pn(tmp_path)
    b.run("join", "phy0-sta0", "172.20.0.1")
    for n in (2, 3, 4):
        assert "endpoint" not in b.peer(n) and "keepalive" not in b.peer(n)
    assert [line for line in b.log() if line.startswith("sleep")] == ["sleep 5"]
    assert sum(line.startswith("ping") for line in b.log()) == 3


def test_join_leaves_alone_a_peer_live_over_another_path(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["peers"]["key2"].update(endpoint="10.0.0.9:52100", keepalive="25")
    s["hs"]["key2"] = NOW - 30
    b.save(s)
    b.run("join", "wan", "192.168.100.1")
    assert b.peer(2)["endpoint"] == "10.0.0.9:52100" and b.peer(2)["keepalive"] == "25"
    assert not any("key2 endpoint" in line for line in b.log())


def test_uplink_down_lets_go_only_the_peers_joined_through_it(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    for n, ep in ((2, "192.168.100.1"), (3, "10.0.0.9")):
        s["peers"][f"key{n}"].update(endpoint=f"{ep}:52100", keepalive="25")
        s["hs"][f"key{n}"] = NOW - 10
    b.save(s)
    (b.root / "var/run/pucknet").mkdir(parents=True)
    (b.root / "var/run/pucknet/joined").write_text("key2 phy0-sta0\nkey3 eth0\n")
    rc, _, err = b.run("down", "phy0-sta0")
    assert rc == 0, err
    assert "endpoint" not in b.peer(2) and "keepalive" not in b.peer(2)
    assert b.peer(3)["endpoint"] == "10.0.0.9:52100"
    assert (b.root / "var/run/pucknet/joined").read_text() == "key3 eth0\n"


def test_the_check_lets_go_a_peer_quiet_for_three_minutes_and_keeps_a_live_one(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["peers"]["key2"].update(endpoint="192.168.100.1:52100", keepalive="25")
    s["hs"]["key2"] = NOW - 181
    s["peers"]["key3"].update(endpoint="10.0.0.9:52100")
    s["hs"]["key3"] = NOW - 60
    s["peers"]["key4"].update(endpoint="10.0.0.7:52100")                       # learned, never shook hands
    b.save(s)
    rc, _, err = b.run("check")
    assert rc == 0, err
    assert "endpoint" not in b.peer(2) and "keepalive" not in b.peer(2)
    assert b.peer(3)["endpoint"] == "10.0.0.9:52100"
    assert "endpoint" not in b.peer(4)


def test_watch_checks_every_minute_until_its_sleep_fails(tmp_path):
    """The box's service: a check, a minute's sleep, again; a peer gone quiet is let go on
    the check after it passes three minutes. A sleep that fails (killed) ends it, cleanly."""
    b = Pn(tmp_path)
    s = b.state()
    s["peers"]["key2"].update(endpoint="192.168.100.1:52100", keepalive="25")
    s["hs"]["key2"] = NOW - 100
    s["sleeps"] = 2
    b.save(s)
    rc, _, err = b.run("watch")
    assert rc == 0, err
    assert [line for line in b.log() if line.startswith("sleep")] == ["sleep 60"] * 3
    assert "endpoint" not in b.peer(2)                   # 100 s, 160 s: kept; 220 s: let go


def test_a_run_waits_for_the_lock_and_the_check_gives_way(tmp_path):
    """R.7f: one run at a time. A live holder (this test's own pid) keeps the lock."""
    import os
    b = Pn(tmp_path)
    s = b.state()
    s["peers"]["key2"].update(endpoint="1.2.3.4:52100")
    s["hs"]["key2"] = NOW - 999
    b.save(s)
    lock = b.root / "var/run/pucknet/lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n")
    b.run("check")
    assert b.peer(2)["endpoint"] == "1.2.3.4:52100"                 # gave way: left as it was
    rc, _, _ = b.run("join", "wan", "192.168.100.1")
    assert rc == 0 and b.state()["now"] >= NOW + 29                  # waited its 30 tries, then skipped
    assert not any("endpoint 192.168.100.1" in line for line in b.log())
    assert lock.exists()                                             # still the holder's


def test_a_dead_holders_lock_is_taken_over(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["peers"]["key2"].update(endpoint="1.2.3.4:52100")
    s["hs"]["key2"] = NOW - 999
    b.save(s)
    lock = b.root / "var/run/pucknet/lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("999999\n")
    b.run("check")
    assert "endpoint" not in b.peer(2) and not lock.exists()


def test_with_no_interface_nothing_is_tried(tmp_path):
    b = Pn(tmp_path)
    s = b.state()
    s["link"] = False
    s["answers"] = {"3": "192.168.100.1"}
    b.save(s)
    assert b.run("join", "wan", "192.168.100.1")[0] == 0
    assert not any(line.startswith("wg set") for line in b.log())


@pytest.mark.parametrize("args", [[], ["join"], ["down"], ["nope"]])
def test_usage(tmp_path, args):
    assert Pn(tmp_path).run(*args)[0] == 2


def test_with_join_off_the_uplink_coming_up_does_nothing(tmp_path):
    """R.12a: no ping, no endpoint."""
    b = Pn(tmp_path, switches="nojoin host")
    s = b.state()
    s["answers"] = {"3": "192.168.100.1"}
    b.save(s)
    assert b.run("join", "wan", "192.168.100.1")[0] == 0
    assert not any(line.startswith(("wg set", "ping")) for line in b.log())


def test_status_says_the_slot_and_switches(tmp_path):
    b = Pn(tmp_path, switches="join nohost")
    s = b.state()
    s["hs"]["key3"] = NOW - 7
    s["peers"]["key3"]["endpoint"] = "192.168.100.1:52100"
    b.save(s)
    rc, out, _ = b.run("status")
    assert out.splitlines() == ["SLOT=1", "MAP=map", "JOIN=join", "HOST=nohost",
                                "PEER=10.102.0.3 7 192.168.100.1:52100 - -"]


def test_status_names_each_box_and_which_way_it_joined(tmp_path):
    """For the pages: the box's name from the peers file, and the device this box joined it
    through (the box it's cabled into), or - (a box cabled into this one joined it)."""
    b = Pn(tmp_path)
    peers = b.root / "etc/pucknet/peers"
    peers.write_text(peers.read_text().replace("10.102.2.0/24\n", "10.102.2.0/24 mcnugget\n")
                     .replace("10.102.3.0/24\n", "10.102.3.0/24 fruit\n"))
    (b.root / "var/run/pucknet").mkdir()
    (b.root / "var/run/pucknet/joined").write_text("key2 eth0.1\n")
    s = b.state()
    s["hs"].update(key2=NOW - 5, key3=NOW - 9)
    s["peers"]["key2"]["endpoint"] = "192.168.100.1:52100"
    b.save(s)
    rc, out, _ = b.run("status")
    assert rc == 0
    assert [x for x in out.splitlines() if x.startswith("PEER=")] == [
        "PEER=10.102.0.2 5 192.168.100.1:52100 mcnugget eth0.1",
        "PEER=10.102.0.3 9 - fruit -"]


def test_rejoin_forgets_the_old_joins_and_joins_through_each_default_route(tmp_path):
    """pucknet restarted (a setup that changed it, a boot): its peers are fresh, so what
    joined is stale and nothing would join again until an uplink came up. rejoin joins
    through every uplink with a default route; one with no gateway (a tunnel) is skipped."""
    b = Pn(tmp_path)
    (b.root / "var/run/pucknet").mkdir()
    (b.root / "var/run/pucknet/joined").write_text("key4 gone0\n")
    s = b.state()
    s["routes"] = ("default via 172.20.0.1 dev phy0-sta0 proto static metric 100\n"
                   "default via 192.168.100.1 dev eth0.1 proto static metric 1000\n"
                   "default dev wg0 scope link\n")
    s["answers"] = {"2": "192.168.100.1"}
    b.save(s)
    rc, _, err = b.run("rejoin")
    assert rc == 0, err
    assert (b.root / "var/run/pucknet/joined").read_text() == "key2 eth0.1\n"
    assert b.peer(2)["endpoint"] == "192.168.100.1:52100" and b.peer(2)["keepalive"] == "25"
    assert "endpoint" not in b.peer(4) or not b.peer(4)["endpoint"]


def test_down_by_either_name_lets_go_what_rejoin_recorded_by_its_device(tmp_path):
    """OpenWrt's hook says an uplink went down by its network (owrt_wan) and its device
    (eth0.1): join records the one, rejoin (from the default routes) the other."""
    b = Pn(tmp_path)
    s = b.state()
    for n in (2, 3):
        s["peers"][f"key{n}"].update(endpoint="192.168.100.1:52100", keepalive="25")
    b.save(s)
    (b.root / "var/run/pucknet").mkdir(parents=True)
    (b.root / "var/run/pucknet/joined").write_text("key2 eth0.1\nkey3 owrt_wan\n")
    rc, _, err = b.run("down", "owrt_wan", "eth0.1")
    assert rc == 0, err
    assert "endpoint" not in b.peer(2) and "endpoint" not in b.peer(3)
    assert (b.root / "var/run/pucknet/joined").read_text() == ""
