"""`wgt gateway` (wgt/gateway.py), what tpk-ctl runs on a gateway for a tunnel-puck link: the files it
writes, byte for byte, as tests/golden/gateway/ pins them (made by gateway.sh, which this replaced, and
kept as they were: a deliberate change edits them by hand and says why), and each step's commands and
printed lines, on a gateway under a temp root with a FakeRunner."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from conftest import golden, temp_paths

from wgt import cli, gateway
from wgt.ctl.applctl import q
from wgt.ctx import Args
from wgt.errors import WgtError
from wgt.system import FakeRunner, Out

# The golden cases: the settings tpk-ctl sends, and what each case adds to them.
BASE = {"PUCK_NAME": "puck1", "GATEWAY_NAME": "bossk", "TPK_LINK": "10.99.0.8/30", "PUCK_PORT": "51825",
        "PUCK_PUBKEY": "pk-of-the-puck=", "WG_IF": "wg0", "TPK_LINK_AVOID": "", "TPK_DISABLED": ""}
CASES = {
    "wgt": {"TPK_ROUTING": "wgt"},
    "tpk": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5 10.20.30.9", "WG_SUBNET": "10.20.30.0/24"},
    "tpk-ipv6": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5", "CLIENT_IP6S": "fd00:20:30::5",
                     "WG_SUBNET": "10.20.30.0/24 10.20.31.0/24"},
    "tpk-disabled": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5", "WG_SUBNET": "10.20.30.0/24",
                     "TPK_DISABLED": "yes"},
}

NOW = 1_800_000_000
WORLD = {                                   # keys, and every rule check finding nothing
    "wg genkey": (0, "gateway-private-key=\n"),
    "wg pubkey": (0, "gateway-public-key=\n"),
    "iptables -C*": (1, ""), "iptables -t nat -C*": (1, ""), "ip6tables -C*": (1, ""),
}


class Gw:
    """A gateway under <tmp>: /etc/wireguard, /etc/systemd/system and /usr/local/sbin moved there."""

    def __init__(self, tmp: Path):
        self.root = str(tmp / "gw")
        self.paths = temp_paths(self.root, wg_dir=f"{self.root}/etc/wireguard",
                                systemd_dir=f"{self.root}/etc/systemd/system", sbin_dir=f"{self.root}/usr/local/sbin")
        for d in (self.paths.wg_dir, self.paths.systemd_dir, self.paths.sbin_dir):
            os.makedirs(d)

    def run(self, step: str, settings: dict, answers: dict = None, dry_run: bool = False):
        """The step as tpk-ctl sends it (each setting quoted by applctl.q, on stdin): its exit
        status, stdout lines, logs and the runner (its calls)."""
        self.err = io.StringIO()
        self.runner = FakeRunner({**WORLD, **(answers or {})}, out=Out(stream=self.err))
        self.runner.dry_run = dry_run
        self.out: list = []
        text = "".join(f"{k}={q(v)}\n" for k, v in settings.items())
        self.rc = gateway.run(Args(dry_run=dry_run), [step], stdin=io.StringIO(text), runner=self.runner,
                              paths=self.paths, emit=self.out.append, clock=lambda: NOW)
        return self

    @property
    def calls(self) -> list:
        return [c.replace(self.root, "") for c in self.runner.calls]

    @property
    def logs(self) -> str:
        return self.err.getvalue().replace(self.root, "")

    def files(self, keys: bool = False) -> dict:
        """Every file under etc/ and usr/ (keys left out unless <keys>: they're random), root-relative,
        the root taken out of their text, with their modes: as the shell harness's Gateway.files."""
        out = {}
        for d, _, names in os.walk(self.root):
            for n in names:
                p = os.path.join(d, n)
                rel = os.path.relpath(p, self.root)
                if rel.startswith(("etc/", "usr/")) and (keys or not rel.endswith((".key", ".pub"))):
                    out[rel] = (Path(p).read_text().replace(self.root, ""), oct(os.stat(p).st_mode & 0o777))
        return dict(sorted(out.items()))

    def conf(self, name: str, text: str) -> None:
        Path(self.paths.wg(name)).write_text(text)


@pytest.fixture
def gw(tmp_path):
    return Gw(tmp_path)


def settings(case: str = "tpk", **more: str) -> dict:
    return {**BASE, **CASES[case], **more}


# --- the files: the shell's golden files ---

@pytest.mark.parametrize("case", sorted(CASES))
def test_link_writes_what_gateway_sh_writes(case, gw):
    gw.run("link", settings(case))
    assert gw.rc == 0
    assert gw.out == ["PUBKEY=gateway-public-key="]
    files = gw.files()
    assert "".join(f"{mode} {rel}\n" for rel, (_, mode) in files.items()) == golden(f"gateway/{case}", "FILES")
    for rel, (text, _) in files.items():
        assert text == golden(f"gateway/{case}", rel.replace("/", "__")), rel
    keys = gw.files(keys=True)
    assert keys["etc/wireguard/wgpk_puck1.key"] == ("gateway-private-key=\n", "0o600")
    assert keys["etc/wireguard/wgpk_puck1.pub"] == ("gateway-public-key=\n", "0o600")
    assert "wg pubkey" in gw.calls and not any("gateway-private-key" in c for c in gw.calls)   # on stdin


@pytest.mark.parametrize("case", sorted(CASES))
def test_link_twice_changes_nothing_and_starts_rather_than_restarts(case, gw):
    gw.run("link", settings(case))
    assert "systemctl restart wg-quick@wgpk_puck1" in gw.calls
    before = gw.files(keys=True)
    gw.run("link", settings(case))
    assert gw.rc == 0 and gw.files(keys=True) == before
    assert "wrote " not in gw.logs and "made " not in gw.logs
    assert "systemctl start wg-quick@wgpk_puck1" in gw.calls and "systemctl restart wg-quick@wgpk_puck1" not in gw.calls
    assert "wg genkey" not in gw.calls                                     # the key is kept


def test_a_changed_client_list_rewrites_and_restarts(gw):
    gw.run("link", settings("tpk"))
    gw.run("link", settings("tpk", CLIENT_IPS="10.20.30.5"))
    assert "wrote /etc/wireguard/wgpk_puck1.conf" in gw.logs
    assert "systemctl restart wg-quick@wgpk_puck1" in gw.calls


def test_link_brings_up_the_kill_switch_and_the_ufw_port(gw):
    gw.run("link", settings("tpk"), {"ufw status": (0, "Status: active\n")})
    calls = gw.calls
    kill = "/usr/local/sbin/tunnel-puck-killswitch-puck1 up"
    order = ["systemctl enable -q tunnel-puck-killswitch-puck1.service",
             "systemctl start tunnel-puck-killswitch-puck1.service", kill, "ufw allow 51825/udp",
             "systemctl enable -q wg-quick@wgpk_puck1", "systemctl restart wg-quick@wgpk_puck1"]
    assert [calls.index(c) for c in order] == sorted(calls.index(c) for c in order)
    assert "ufw: allowed 51825/udp" in gw.logs


def test_wgt_routing_drops_a_tpk_dropin_left_from_before(gw):
    gw.run("link", settings("tpk"))
    dropin = Path(gw.paths.systemd_dir, "wg-quick@wgpk_puck1.service.d")
    assert dropin.is_dir()
    gw.run("link", settings("wgt"))
    assert not dropin.exists()


def test_link_reads_the_subnets_from_wg_if_when_wg_subnet_is_empty(gw):
    gw.run("link", settings("tpk", WG_SUBNET=""),
           {"ip -4 route show dev wg0 proto kernel scope link":
            (0, "10.20.30.0/24 proto kernel scope link src 10.20.30.1\n")})
    assert gw.files()["etc/wireguard/wgpk_puck1.conf"][0] == golden("gateway/tpk", "etc__wireguard__wgpk_puck1.conf")


def test_link_prunes_the_rules_of_clients_taken_out(gw):
    rules = ("904:\tfrom 10.20.30.5 iif wg0 lookup 262\n904:\tfrom 10.20.30.7 iif wg0 lookup 262\n"
             "905:\tfrom 10.20.30.7 iif wg0 unreachable\n906:\tfrom 10.20.30.8 iif wg0 lookup 263\n"
             "904:\tfrom 10.20.30.6 iif wg1 lookup 262\n")
    nat = ("-A PREROUTING -s 10.20.30.7/32 -i wg0 -p udp -m udp --dport 53 -j DNAT --to-destination 10.99.0.10\n"
           "-A PREROUTING -s 10.20.30.5/32 -i wg0 -p udp -m udp --dport 53 -j DNAT --to-destination 10.99.0.10\n"
           "-A PREROUTING -s 10.20.30.7/32 -i wg0 -p udp -m udp --dport 53 -j DNAT --to-destination 10.99.0.14\n")
    gw.run("link", settings("tpk", CLIENT_IPS="10.20.30.5"), {
        "ip rule show": (0, rules), "ip -6 rule show": (0, "905:\tfrom fd00::7 iif wg0 unreachable\n"),
        "iptables -t nat -S PREROUTING": (0, nat)})
    dels = [c for c in gw.calls if " del " in c or " -D " in c]
    assert dels == ["ip rule del priority 904 from 10.20.30.7 iif wg0",
                    "ip rule del priority 905 from 10.20.30.7 iif wg0",
                    "ip -6 rule del priority 905 from fd00::7 iif wg0",
                    "iptables -t nat -D PREROUTING -s 10.20.30.7/32 -i wg0 -p udp -m udp --dport 53 -j DNAT "
                    "--to-destination 10.99.0.10"]
    assert "removed rule 904 for 10.20.30.7" in gw.logs and "removed the DNS redirect for 10.20.30.7" in gw.logs


def test_a_disabled_link_prunes_its_clients_routing_but_keeps_their_kill_switch(gw):
    gw.run("link", settings("tpk-disabled"), {
        "ip rule show": (0, "904:\tfrom 10.20.30.5 iif wg0 lookup 262\n905:\tfrom 10.20.30.5 iif wg0 unreachable\n"),
        "iptables -t nat -S PREROUTING": (0, "-A PREROUTING -s 10.20.30.5/32 -i wg0 -p udp -m udp --dport 53 -j DNAT "
                                              "--to-destination 10.99.0.10\n")})
    dels = [c for c in gw.calls if " del " in c or " -D " in c]
    assert dels == ["ip rule del priority 904 from 10.20.30.5 iif wg0",
                    "iptables -t nat -D PREROUTING -s 10.20.30.5/32 -i wg0 -p udp -m udp --dport 53 -j DNAT "
                    "--to-destination 10.99.0.10"]


def test_a_dry_run_link_writes_nothing_and_prints_no_key(gw):
    gw.run("link", settings("tpk"), dry_run=True)
    assert gw.rc == 0 and gw.files(keys=True) == {} and gw.out == []
    assert "would write /etc/wireguard/wgpk_puck1.conf" in gw.logs


# --- refusals ---

@pytest.mark.parametrize("more, error", [
    ({"WG_IF": "wg 0"}, "WG_IF must be an interface name"),
    ({"WG_IF": "wg0;reboot"}, "WG_IF must be an interface name"),
    ({"TPK_ROUTING": "both"}, "TPK_ROUTING must be tpk or wgt"),
    ({"PUCK_PUBKEY": ""}, "PUCK_PUBKEY is not set"),
    ({"PUCK_PORT": "51x"}, "PUCK_PORT must be a number"),
    ({"CLIENT_IPS": "10.20.30.5 not-an-ip"}, "not an IPv4 address: 'not-an-ip'"),
    ({"CLIENT_IP6S": "fd00::5 nope"}, "not an IPv6 address: 'nope'"),
    ({"WG_SUBNET": "10.20.30.0/24;x"}, "not an IPv4 address"),
    ({"TPK_LINK": "10.99.0.9/30"}, "TPK_LINK must start a /30"),
    ({"PUCK_NAME": "Puck"}, "a puck's name starts with a lowercase letter"),
])
def test_link_refuses_before_writing_anything(gw, more, error):
    with pytest.raises(WgtError, match=error):
        gw.run("link", settings("tpk", **more))
    assert gw.files(keys=True) == {}


def test_link_refuses_a_slash30_another_link_has(gw):
    gw.conf("wgpk_other.conf", "[Interface]\nAddress = 10.99.0.9/30\nListenPort = 51900\n")
    with pytest.raises(WgtError, match=r"10\.99\.0\.8/30 is already used here, by wgpk_other: empty TPK_LINK"):
        gw.run("link", settings("tpk"))
    with pytest.raises(WgtError, match="already used here, by eth1"):
        gw.run("link", settings("tpk", TPK_LINK="10.99.0.12/30"),
               {"ip -o -4 addr show": (0, "3: eth1    inet 10.99.0.14/30 brd 10.99.0.15 scope global eth1\n")})
    assert list(gw.files(keys=True)) == ["etc/wireguard/wgpk_other.conf"]


def test_link_refuses_a_port_in_use_unless_its_this_links(gw):
    busy = {"ss -Hlun sport = :51825": (0, "UNCONN 0 0 0.0.0.0:51825 0.0.0.0:*\n")}
    with pytest.raises(WgtError, match="UDP port 51825 is already in use"):
        gw.run("link", settings("tpk"), busy)
    gw.run("link", settings("tpk"), {**busy, "wg show wgpk_puck1 listen-port": (0, "51825\n")})
    assert gw.rc == 0


def test_tpk_routing_needs_wg_if_here(gw):
    with pytest.raises(WgtError, match="no interface wg0 here"):
        gw.run("link", settings("tpk"), {"ip link show wg0": (1, "")})
    gw.run("link", settings("wgt"), {"ip link show wg0": (1, "")})
    assert gw.rc == 0


# --- pick ---

def test_pick_takes_the_first_free_slash30_and_port(gw):
    gw.run("pick", settings("tpk", TPK_LINK="", PUCK_PORT=""))
    assert gw.out == ["LINK=10.99.0.0/30", "PORT=51821"]
    assert "picked TPK_LINK=10.99.0.0/30" in gw.logs and "picked PUCK_PORT=51821" in gw.logs
    assert gw.files(keys=True) == {}


def test_pick_passes_over_what_is_used_here_and_by_the_pucks_other_links(gw):
    gw.conf("wgpk_other.conf", "[Interface]\nAddress = 10.99.0.5/30\nListenPort = 51821\n")
    gw.run("pick", settings("tpk", TPK_LINK="", PUCK_PORT="", TPK_LINK_AVOID="10.99.0.0/30 10.99.0.12/30"), {
        "ip -o -4 addr show": (0, "5: wgx    inet 10.99.0.10/30 scope global wgx\n"),
        "ss -Hlun sport = :51822": (0, "UNCONN 0 0 *:51822 *:*\n")})
    assert gw.out == ["LINK=10.99.0.16/30", "PORT=51823"]   # .0 avoided, .4 a config's, .8 an interface's, .12 avoided


def test_pick_keeps_the_links_own_values(gw):
    gw.conf("wgpk_puck1.conf", "[Interface]\nAddress = 10.99.0.21/30\nListenPort = 51830\n")
    gw.run("pick", settings("tpk", TPK_LINK="", PUCK_PORT=""))
    assert gw.out == ["LINK=10.99.0.20/30", "PORT=51830"] and "picked" not in gw.logs


def test_pick_with_both_set_prints_nothing(gw):
    gw.run("pick", settings("tpk"))
    assert gw.out == [] and gw.rc == 0


def test_pick_with_every_slash30_used_stops(gw):
    avoid = " ".join(f"10.99.0.{h}/30" for h in range(0, 253, 4))
    with pytest.raises(WgtError, match="every /30 in 10.99.0.0/24 is in use"):
        gw.run("pick", settings("tpk", TPK_LINK="", TPK_LINK_AVOID=avoid))


def test_link_prints_what_it_picked_before_the_key(gw):
    gw.run("link", settings("wgt", TPK_LINK="", PUCK_PORT=""))
    assert gw.out == ["LINK=10.99.0.0/30", "PORT=51821", "PUBKEY=gateway-public-key="]
    assert "Address = 10.99.0.1/30" in gw.files()["etc/wireguard/wgpk_puck1.conf"][0]


# --- test ---

TPK_UP = {
    "wg show wgpk_puck1 latest-handshakes": (0, f"puck-key=\t{NOW - 12}\n"),
    "ip route show table 262": (0, "default dev wgpk_puck1 scope link\n10.20.30.0/24 dev wg0 scope link\n"),
    "ip rule show": (0, "904:\tfrom 10.20.30.5 iif wg0 lookup 262\n905:\tfrom 10.20.30.5 iif wg0 unreachable\n"
                        "905:\tfrom 10.20.30.9 iif wg0 unreachable\n"),
}


def test_test_passes_a_working_link_and_fails_what_isnt(gw):
    gw.run("link", settings("tpk"))
    gw.run("test", settings("tpk"), TPK_UP)
    assert gw.out == [
        "PASS  wgpk_puck1 is up", "PASS  wgpk_puck1 handshake 12s ago",
        "PASS  the puck answers on the link (ping 10.99.0.10)", "PASS  kill switch is on",
        "PASS  table 262 sends to the puck",
        "PASS  10.20.30.5: routed through the puck (rule 904)", "PASS  10.20.30.5: kill switch (rule 905)",
        "FAIL  10.20.30.9: routed through the puck (rule 904)", "PASS  10.20.30.9: kill switch (rule 905)"]
    assert gw.rc == 1
    assert "ping -c 2 -W 2 10.99.0.10" in gw.calls
    assert "systemctl is-active -q tunnel-puck-killswitch-puck1.service" in gw.calls


def test_test_of_a_disabled_link_wants_no_routing(gw):
    gw.run("link", settings("tpk-disabled"))
    gw.run("test", settings("tpk-disabled"),
           {**TPK_UP, "ip rule show": (0, "905:\tfrom 10.20.30.5 iif wg0 unreachable\n")})
    assert gw.rc == 0
    assert gw.out[5:] == ["INFO  disabled: CLIENT_IPS get no routing to the puck, "
                          "only the kill switch (tpk-ctl enable)",
                          "PASS  10.20.30.5: not routed through the puck (disabled)",
                          "PASS  10.20.30.5: kill switch (rule 905)"]


def test_test_says_a_stale_handshake_and_a_link_not_set_up(gw):
    gw.run("test", settings("tpk"))
    assert gw.out == ["FAIL  wgpk_puck1 isn't set up (tpk-ctl link)"] and gw.rc == 1
    gw.run("link", settings("tpk"))
    gw.run("test", settings("tpk"), {**TPK_UP, "wg show wgpk_puck1 latest-handshakes": (0, f"k\t{NOW - 180}\n")})
    assert "FAIL  wgpk_puck1 has no recent handshake from the puck" in gw.out


def test_test_with_wgt_routing_asks_wgt_for_each_jump(gw):
    gw.run("link", settings("wgt"))
    gw.run("test", settings("wgt", JUMP_CODE="puck1", JUMP_LAN_CODE="puck-a", JUMP_LANONLY_CODE="puck"),
           {**TPK_UP, f"{gateway.WGT} jump list": (0, "  puck1   Puck (puck1)  up\n  puck-l  other\n")})
    # grep -w's words, as gateway.sh: '-' ends one, so 'puck' is found in 'puck-l'
    assert gw.out[3:] == ["PASS  wgt has jump 'puck1'", "FAIL  wgt has jump 'puck-a'", "PASS  wgt has jump 'puck'"]
    assert gw.rc == 1


# --- clients ---

def test_clients_reads_each_ones_peer_from_the_dump(gw):
    dump = ("server-priv\tserver-pub\t51820\toff\n"
            f"pk-a\t(none)\t1.2.3.4:5\t10.20.30.5/32,fd00::5/128\t{NOW - 30}\t100\t200\toff\n"
            "pk-b\t(none)\t(none)\t10.20.30.9/32\t0\t0\t0\toff\n"
            f"pk-c\t(none)\t(none)\t10.20.30.50/32\t{NOW - 5}\t7\t8\toff\n")
    gw.run("clients", settings("tpk", CLIENT_IPS="10.20.30.5 10.20.30.9 10.20.30.7"), {"wg show wg0 dump": (0, dump)})
    assert gw.out == ["CLIENT 10.20.30.5 30 100 200", "CLIENT 10.20.30.9 none 0 0", "CLIENT 10.20.30.7 missing 0 0"]
    assert gw.rc == 0 and gw.files(keys=True) == {}


# --- undo ---

def test_undo_removes_the_link_its_kill_switch_rules_and_ufw_port(gw):
    gw.run("link", settings("tpk-ipv6"))
    gw.run("undo", settings("tpk-ipv6"), {
        "ufw status": (0, "Status: active\n"),
        "ip rule show": (0, "904:\tfrom 10.20.30.5 iif wg0 lookup 262\n905:\tfrom 10.20.30.5 iif wg0 unreachable\n"),
        "ip -6 rule show": (0, "905:\tfrom fd00:20:30::5 iif wg0 unreachable\n"),
        "iptables -t nat -S PREROUTING": (0, "-A PREROUTING -s 10.20.30.5/32 -i wg0 -p tcp -m tcp --dport 53 -j DNAT "
                                              "--to-destination 10.99.0.10\n")})
    assert gw.rc == 0 and gw.files(keys=True) == {}
    assert not Path(gw.paths.systemd_dir, "wg-quick@wgpk_puck1.service.d").exists()
    for c in ("systemctl disable -q --now wg-quick@wgpk_puck1", "ip rule del priority 904 from 10.20.30.5 iif wg0",
              "ip rule del priority 905 from 10.20.30.5 iif wg0",
              "ip -6 rule del priority 905 from fd00:20:30::5 iif wg0",
              "iptables -t nat -D PREROUTING -s 10.20.30.5/32 -i wg0 -p tcp -m tcp --dport 53 -j DNAT "
              "--to-destination 10.99.0.10",
              "ip route flush table 262", "iptables -C FORWARD -i wg0 -o wgpk_puck1 -j ACCEPT",
              "iptables -t nat -C POSTROUTING -o wgpk_puck1 -j MASQUERADE",
              "systemctl disable -q --now tunnel-puck-killswitch-puck1.service", "ufw delete allow 51825/udp"):
        assert c in gw.calls, c
    assert "wgpk_puck1 removed" in gw.logs


def test_undo_deletes_a_forward_rule_as_often_as_it_is_there(gw):
    class Twice(FakeRunner):
        left = 2

        def _exec(self, args, check, input=None, capture=False):
            if list(args[:2]) == ["iptables", "-C"] and args[3:5] == ["-i", "wg0"]:
                self.calls.append(" ".join(args))
                return (0, "") if self.left else (1, "")
            if list(args[:2]) == ["iptables", "-D"] and args[3:5] == ["-i", "wg0"]:
                self.left -= 1
            return super()._exec(args, check, input, capture)
    gw.run("link", settings("tpk"))
    runner = Twice(WORLD, out=Out(stream=io.StringIO()))
    text = "".join(f"{k}={q(v)}\n" for k, v in settings("tpk").items())
    gateway.run(Args(), ["undo"], stdin=io.StringIO(text), runner=runner, paths=gw.paths, emit=print)
    assert runner.calls.count("iptables -D FORWARD -i wg0 -o wgpk_puck1 -j ACCEPT") == 2


def test_undo_of_wgt_routing_and_without_ufw_leaves_ufw_alone(gw):
    gw.run("link", settings("wgt"))
    gw.run("undo", settings("wgt"))
    assert gw.files(keys=True) == {} and not any(c.startswith("ufw delete") for c in gw.calls)
    assert "systemctl disable -q --now tunnel-puck-killswitch-puck1.service" not in gw.calls   # there's none


# --- stdin, words, the command line ---

def test_settings_are_read_as_sh_reads_tpk_ctls_lines():
    text = "# a comment\n\nA='it'\\''s'\nB=''\nC=plain\nD=\"double $HOME\"\n"
    assert gateway.read_settings(text) == {"A": "it's", "B": "", "C": "plain", "D": "double $HOME"}


@pytest.mark.parametrize("line", ["PUCK_PUBKEY='secret-value", "echo secret-value", "A=1 B=secret-value",
                                  "1A=secret-value", "=secret-value"])
def test_a_line_that_isnt_one_assignment_stops_without_showing_it(line):
    with pytest.raises(WgtError) as e:
        gateway.read_settings(f"A='1'\n{line}\n")
    assert str(e.value) == "settings line 2 isn't NAME='value'" and "secret" not in str(e.value)


@pytest.mark.parametrize("words, error", [([], "usage: wgt gateway"), (["nope"], "usage: wgt gateway"),
                                          (["link", "x"], "unexpected: x")])
def test_wrong_words_are_refused(gw, words, error):
    with pytest.raises(WgtError, match=error):
        gateway.run(Args(), words, stdin=io.StringIO(""), runner=FakeRunner(), paths=gw.paths)


def test_wgt_gateway_is_a_command_that_needs_root(capsys, monkeypatch):
    monkeypatch.delenv("WGT_SKIP_PREFLIGHT", raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert cli.main(["gateway", "pick"]) == 1
    assert "ERROR: must run as root" in capsys.readouterr().err
    assert "gateway pick|link|test|clients|undo" in cli.USAGE
