"""pucknet-route (wgt/ctl/pucknet_route.py): this computer's route to pucknet, against what
macOS and Linux print (fakes for networksetup, ipconfig, route, netstat and ip), and a store
with one box. Nothing runs as root: the sudo commands are collected."""

from pathlib import Path

import pytest

from wgt.ctl import pucknet_route as pr

SERVICES = """An asterisk (*) denotes that a network service is disabled.
(1) Wi-Fi
(Hardware Port: Wi-Fi, Device: en0)

(2) AX88179A
(Hardware Port: AX88179A, Device: en6)

(3) USB 10/100/1000 LAN
(Hardware Port: USB 10/100/1000 LAN, Device: en8)

(4) dengar.warp.mbp-1
(Hardware Port: com.wireguard.macos, Device: )
"""


class Mac:
    """What macOS answers; kept routes per service, and a route of pucknet's own or not."""

    def __init__(self, kept=None, own=False):
        self.kept = kept or {}
        self.own = own
        self.sudo_calls = []

    def run(self, argv):
        if argv == ["uname"]:
            return 0, "Darwin\n"
        if argv[0] == "networksetup" and argv[1] == "-listnetworkserviceorder":
            return 0, SERVICES
        if argv[:3] == ["route", "-n", "get"]:
            if argv[3] == "default":
                return 0, "   route to: default\n    gateway: 172.20.0.1\n  interface: en0\n"
            return 0, "    gateway: 192.168.100.1\n  interface: en8\n"
        if argv[:2] == ["ipconfig", "getoption"]:
            return {"en0": (0, "172.20.0.1\n"), "en8": (0, "192.168.100.1\n")}.get(argv[2], (1, ""))
        if argv[:2] == ["networksetup", "-getadditionalroutes"]:
            routes = self.kept.get(argv[2], [])
            if not routes:
                return 0, f"There are no additional IPv4 routes on {argv[2]}.\n"
            return 0, "".join(" ".join(r) + "\n" for r in routes)
        if argv[0] == "netstat":
            own = "10.102/16          192.168.100.1      UGSc     en8\n" if self.own else ""
            return 0, "Routing tables\n\nInternet:\nDestination        Gateway\ndefault  172.20.0.1  UGScg  en0\n" + own
        raise AssertionError(argv)

    def sudo(self, argv):
        self.sudo_calls.append(argv)
        return 0


@pytest.fixture
def store(tmp_path, monkeypatch):
    home = tmp_path / "wg-tunnels"
    monkeypatch.setenv("WG_CONFIG_HOME", str(home))
    r = home / "fleet/appliances/mcnugget/router"
    r.mkdir(parents=True)
    (r / "router.conf").write_text('SSH="root@192.168.100.1"\n')
    return home


def test_the_links_are_those_with_a_router_naming_your_box_and_the_internet(store):
    found = pr.links(Mac().run, True)
    assert list(map(pr.shown, found)) == [
        "Wi-Fi (en0)   router 172.20.0.1   internet now",
        "USB 10/100/1000 LAN (en8)   router 192.168.100.1   mcnugget (your box)"]


def test_add_for_now_by_box_name(store):
    m = Mac()
    assert pr.main(["add", "mcnugget"], run=m.run, sudo=m.sudo) == 0
    assert m.sudo_calls == [["route", "-n", "add", "-net", "10.102.0.0/16", "192.168.100.1"]]


def test_add_kept_replaces_an_old_route_and_keeps_the_services_others(store):
    """networksetup sets a service's routes as one list: the others stay, an old pucknet one
    goes, the new one is added; an old route of pucknet's own is deleted first."""
    m = Mac(kept={"USB 10/100/1000 LAN": [("10.50.0.0", "255.255.0.0", "192.168.100.9"),
                                          ("10.102.0.0", "255.255.0.0", "192.168.100.7")]}, own=True)
    assert pr.main(["add", "en8", "keep"], run=m.run, sudo=m.sudo) == 0
    assert m.sudo_calls == [
        ["route", "-n", "delete", "-net", "10.102.0.0/16"],
        ["route", "-n", "add", "-net", "10.102.0.0/16", "192.168.100.1"],
        ["networksetup", "-setadditionalroutes", "USB 10/100/1000 LAN",
         "10.50.0.0", "255.255.0.0", "192.168.100.9", "10.102.0.0", "255.255.0.0", "192.168.100.1"]]


def test_remove_takes_both_away_and_leaves_the_other_routes(store):
    m = Mac(kept={"USB 10/100/1000 LAN": [("10.50.0.0", "255.255.0.0", "192.168.100.9"),
                                          ("10.102.0.0", "255.255.0.0", "192.168.100.1")]}, own=True)
    assert pr.main(["remove"], run=m.run, sudo=m.sudo) == 0
    assert m.sudo_calls == [
        ["route", "-n", "delete", "-net", "10.102.0.0/16"],
        ["networksetup", "-setadditionalroutes", "USB 10/100/1000 LAN", "10.50.0.0", "255.255.0.0", "192.168.100.9"]]


def test_status_says_where_it_goes_and_whats_kept(store, capsys):
    m = Mac(kept={"USB 10/100/1000 LAN": [("10.102.0.0", "255.255.0.0", "192.168.100.1")]})
    pr.main(["status"], run=m.run, sudo=m.sudo)
    assert capsys.readouterr().out.splitlines() == [
        "10.102.0.0/16 goes through 192.168.100.1 (en8)", "kept on USB 10/100/1000 LAN: through 192.168.100.1"]


def test_the_picker_lists_the_links_then_asks_now_or_kept(store, monkeypatch, capsys):
    monkeypatch.setattr(pr, "have_tty", lambda: True)
    answers = iter(["2", "1"])
    m = Mac()
    pr.main([], run=m.run, sudo=m.sudo, ask=lambda _: next(answers))
    shown = capsys.readouterr().out
    assert "  2) USB 10/100/1000 LAN (en8)   router 192.168.100.1   mcnugget (your box)" in shown
    assert m.sudo_calls == [["route", "-n", "add", "-net", "10.102.0.0/16", "192.168.100.1"]]


def test_no_such_link_and_no_terminal_say_what_to_do(store, monkeypatch, capsys):
    m = Mac()
    assert pr.main(["add", "nope"], run=m.run, sudo=m.sudo) == 1
    assert "no link 'nope' (one of: en0, mcnugget)" in capsys.readouterr().err
    monkeypatch.setattr(pr, "have_tty", lambda: False)
    assert pr.main([], run=m.run, sudo=m.sudo) == 1
    assert "pucknet-route add <device|box> [now|keep]" in capsys.readouterr().err
    assert m.sudo_calls == []


def test_linux_replaces_the_route_through_the_link_and_keeps_nothing(store):
    def run(argv):
        if argv == ["uname"]:
            return 0, "Linux\n"
        if argv[:3] == ["ip", "-4", "route"]:
            return 0, "default via 192.168.100.1 dev eth1 proto dhcp metric 100\ndefault via 10.0.0.1 dev wlan0\n"
        raise AssertionError(argv)
    calls = []
    assert pr.main(["add", "mcnugget", "keep"], run=run, sudo=lambda a: calls.append(a) or 0) == 0
    assert calls == [["ip", "route", "replace", "10.102.0.0/16", "via", "192.168.100.1", "dev", "eth1"]]


def test_the_launcher_is_there():
    assert (Path(pr.__file__).parents[2] / "bin" / "pucknet-route").stat().st_mode & 0o111
