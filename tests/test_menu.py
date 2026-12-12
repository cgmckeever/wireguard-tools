"""The menus people get from wgt-ctl, tpk-ctl and wrt-ctl run with no arguments at a terminal
(wgt/ctl/menu.py, and each tool's menu.py): every choice numbered or lettered, the values an
action needs picked from what the store knows, the command shown, then run through the
tool's own main. The command line itself isn't changed (the parity goldens pin it)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from wgt.ctl import menu

CONF = """# wireguard-tools client: r1 on dengar
[Interface]
PrivateKey = {key}
Address = 10.8.0.9/32
[Peer]
PublicKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
Endpoint = dengar.example:51820
AllowedIPs = 0.0.0.0/0
"""


def answers(*said):
    it = iter(said)
    return lambda prompt="": next(it)


def test_the_loop_runs_what_was_picked_through_main_and_comes_back():
    ran = []

    def main(words):
        ran.append(words)
        return 0

    sections = [("Everyday", [menu.Action("Status", lambda: ["status"]),
                              menu.Action("Use one", lambda t: ["use", t],
                                          [menu.Pick("Which?", lambda: [("wg_a", "a"), ("wg_b", "b")])])]),
                ("Risky", [menu.Action("Reboot", lambda: ["reboot"], confirm="Sure?")])]
    # 1 status; 2 use -> pick 2; 2 again -> back; 3 reboot -> no; 3 -> yes; nonsense; q
    rc = menu.run(lambda: "tool", lambda: sections, main, "tool",
                  answers("1", "", "2", "2", "", "2", "b", "3", "2", "3", "1", "", "zz", "q"))
    assert rc == 0 and ran == [["status"], ["use", "wg_b"], ["reboot"]]


def test_nothing_to_pick_and_typed_values():
    ran = []
    sections = [("S", [menu.Action("None to pick", lambda v: ["x", v], [menu.Pick("Which?", list)]),
                       menu.Action("Typed", lambda v: ["y", v], [menu.Pick("Name")])])]
    menu.run(lambda: "t", lambda: sections, lambda w: ran.append(w) or 0, "t",
             answers("1", "2", "", "2", "phone", "", "q"))
    assert ran == [["y", "phone"]]


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = tmp_path / "wg-tunnels"
    monkeypatch.setenv("WG_CONFIG_HOME", str(s))
    r = s / "fleet" / "appliances" / "r1" / "router"
    r.mkdir(parents=True)
    (r / "router.conf").write_text('SSH="root@10.0.0.1"\n')
    c = s / "devices" / "r1" / "config"
    c.mkdir(parents=True)
    (c / "dengar.r1.conf").write_text(CONF.format(key="a" * 43 + "="))
    (c / "dengar.warp.r1.conf").write_text(CONF.format(key="b" * 43 + "="))
    login = s / "fleet" / "servers" / "dengar"
    login.mkdir(parents=True)
    (login / "login").write_text("root@dengar.example\n")
    return s


def test_wrt_menu_offers_the_routers_tunnels_and_configs_from_the_store(store, monkeypatch):
    from wgt.wrt import menu as wrt_menu
    ran = []
    monkeypatch.setattr(wrt_menu, "tty_line", answers(
        "3", "1", "",                   # use a tunnel: the first
        "3", "3", "",                   # use: none (after the two tunnels)
        "4", "1", "",                   # kill switch on
        "12", "1", "",                  # remove a tunnel: its first config
        "11", "1", "",                  # add a tunnel on dengar
        "q"))
    rc = wrt_menu.run(lambda w: ran.append(w) or 0)
    assert rc == 0
    assert ran[0][:2] == ["r1", "use"] and ran[0][2].startswith("wg_")
    assert ran[1] == ["r1", "use", "none"] and ran[2] == ["r1", "killswitch", "on"]
    assert ran[3] in (["r1", "remove", "dengar", "r1"], ["r1", "remove", "dengar", "warp.r1"])
    assert ran[4] == ["r1", "add", "dengar"]


def test_wrt_ctl_opens_its_menu_only_for_a_person(store, monkeypatch, capsys):
    """No arguments at a terminal: the menu; piped (a script, an agent): the usage, as before."""
    import wgt.wrt as wrt
    monkeypatch.setattr(menu, "at_terminal", lambda: False)
    assert wrt.main([]) == 0 and "wrt-ctl new <router>" in capsys.readouterr().out
    opened = []
    from wgt.wrt import menu as wrt_menu
    monkeypatch.setattr(wrt_menu, "run", lambda main: opened.append(main) or 0)
    monkeypatch.setattr(menu, "at_terminal", lambda: True)
    assert wrt.main([]) == 0 and len(opened) == 1
    assert wrt.main(["menu"]) == 0 and len(opened) == 2
    assert os.environ.get("WG_CONFIG_HOME", "").endswith("wg-tunnels") and Path(store).exists()
