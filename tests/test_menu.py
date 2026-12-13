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
    # topic 1: status; use -> pick 2; use again -> back; b to the topics; topic 2: reboot -> no,
    # reboot -> yes; nonsense; b; nonsense at the topics; q
    rc = menu.run(lambda: "tool", lambda: sections, main, "tool",
                  answers("1", "1", "", "2", "2", "", "2", "b", "b",
                          "2", "1", "2", "1", "1", "", "zz", "b", "9", "q"))
    assert rc == 0 and ran == [["status"], ["use", "wg_b"], ["reboot"]]


def test_nothing_to_pick_and_typed_values():
    ran = []
    sections = [("S", [menu.Action("None to pick", lambda v: ["x", v], [menu.Pick("Which?", list)]),
                       menu.Action("Typed", lambda v: ["y", v], [menu.Pick("Name")])])]
    menu.run(lambda: "t", lambda: sections, lambda w: ran.append(w) or 0, "t",
             answers("1", "1", "2", "", "2", "phone", "", "q"))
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
        "1",                            # Everyday
        "3", "1", "",                   # use a tunnel: the first
        "3", "3", "",                   # use: none (after the two tunnels)
        "4", "1", "",                   # kill switch on
        "b", "4",                       # back to the topics; Tunnels
        "3", "1", "",                   # remove a tunnel: its first config
        "2", "1", "",                   # add a tunnel on dengar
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
    monkeypatch.setattr(menu, "can_ask", lambda: False)        # menu by name, no terminal: refused, not a loop
    assert wrt.main(["menu"]) == 1 and len(opened) == 1 and "needs a terminal" in capsys.readouterr().err
    monkeypatch.setattr(menu, "can_ask", lambda: True)
    assert wrt.main(["menu"]) == 0 and len(opened) == 2
    assert os.environ.get("WG_CONFIG_HOME", "").endswith("wg-tunnels") and Path(store).exists()


def test_tpk_menu_picks_the_gateway_from_the_store_and_skips_it_when_theres_one(tmp_path, monkeypatch):
    s = tmp_path / "wg-tunnels"
    monkeypatch.setenv("WG_CONFIG_HOME", str(s))
    g = s / "fleet" / "appliances" / "p1" / "puck" / "gateways"
    g.mkdir(parents=True)
    (g.parent / "puck.conf").write_text('SSH_LAN="root@10.20.30.1"\n')
    (g / "dengar.conf").write_text("")
    from wgt.tpk import menu as tpk_menu
    ran = []
    monkeypatch.setattr(tpk_menu, "tty_line", answers(
        "1",                           # Everyday
        "4", "iphone", "2", "",        # a config: the only gateway taken; the device; internet + friend's LAN
        "4", "tab", "1", "",           # ... the internet only (no flags)
        "6", "steve", "",              # one device's clients off
        "q"))
    assert tpk_menu.run(lambda w: ran.append(w) or 0) == 0
    assert ran == [["p1.dengar", "client", "iphone", "--egress", "--lan"], ["p1.dengar", "client", "tab"],
                   ["p1", "disable", "steve"]]
    (g / "boba.conf").write_text("")
    monkeypatch.setattr(tpk_menu, "tty_line", answers("1", "4", "1", "x", "4", "", "q"))   # two: asked (boba first)
    ran.clear()
    tpk_menu.run(lambda w: ran.append(w) or 0)
    assert ran == [["p1.boba", "client", "x", "--puck"]]


def test_wgt_ctl_menu_lists_servers_from_the_store_and_asks_one_for_configs_only_when_needed(store, monkeypatch):
    from wgt.ctl import ctlmenu, remote
    asked = []

    def ssh(target, cmd, **kw):
        asked.append((target, cmd))
        return 0, "phone\thost\t-\t41s ago\t1.0M/2.0M\nwarp.phone\thost\t-\tnever\t0/0\n"
    monkeypatch.setattr(remote, "ssh", ssh)
    ran = []
    monkeypatch.setattr(ctlmenu, "tty_line", answers(
        "1",                            # the server: dengar (the only one listed)
        "1", "1", "",                   # Everyday: at a glance
        "b", "2",                       # Clients
        "1", "ipad", "2", "",           # add a device: this server only
        "2", "2", "",                   # show a config as QR: the second (asks dengar for its list)
        "b", "s", "a",                  # every server
        "1", "1", "",                   # Everyday: at a glance, on all
        "q"))
    assert ctlmenu.run(lambda w: ran.append(w) or 0) == 0
    assert ran == [["dengar", "summary"], ["dengar", "client", "add", "ipad", "--exit", "host"],
                   ["dengar", "client", "show", "warp.phone", "--qr"], ["all", "summary"]]
    assert [c for _, c in asked] == [asked[0][1]] and "client list --tsv" in asked[0][1]


def test_wgt_ctl_without_arguments_opens_the_menu_only_at_a_terminal(store, monkeypatch):
    from wgt import ctl
    from wgt.ctl import ctlmenu, remote
    listed, opened = [], []
    monkeypatch.setattr(remote, "cmd_list", lambda: listed.append(1))
    monkeypatch.setattr(ctlmenu, "run", lambda main: opened.append(1) or 0)
    monkeypatch.setattr(menu, "at_terminal", lambda: False)
    assert ctl.main([]) == 0 and listed == [1] and opened == []
    monkeypatch.setattr(menu, "at_terminal", lambda: True)
    assert ctl.main([]) == 0 and opened == [1]
    monkeypatch.setattr(menu, "can_ask", lambda: False)
    assert ctl.main(["menu"]) != 0 and opened == [1]
    assert ctl.main(["list"]) == 0 and listed == [1, 1]


def test_yes_or_no_questions_are_numbered_and_y_and_n_still_work(monkeypatch):
    """applctl.ask_yes (the appliance tools) and ui.yes (wgt, wgt-ctl): 1) yes 2) no on screen;
    1/y/yes and 2/n/no taken; anything else asked again; Enter: the default (ask_yes: no)."""
    from wgt import ui
    from wgt.ctl import applctl
    monkeypatch.setattr(applctl, "have_tty", lambda: True)
    for said, want in ((("1",), True), (("y",), True), (("",), False), (("maybe", "2"), False), (("no",), False)):
        monkeypatch.setattr(applctl, "tty_line", answers(*said))
        assert applctl.ask_yes("Go?") is want, said
    shown = []
    monkeypatch.setattr(ui, "say", shown.append)
    for said, default, want in ((("",), True, True), (("",), False, False), (("x", "1"), False, True),
                                (("n",), True, False), (("yes",), False, True)):
        replies = iter(said)
        monkeypatch.setattr(ui, "ask", lambda prompt, gone="", replies=replies: next(replies))
        assert ui.yes("Go?", default) is want, said
    assert "      1) yes\n      2) no\n" in shown[0]


def test_pick_one_numbers_the_boxes_and_stops_a_script_with_the_hint(monkeypatch):
    """applctl.pick_one: tpk-ctl's pucks and gateways, wrt-ctl's routers."""
    import pytest

    from wgt.ctl import applctl
    monkeypatch.setattr(applctl, "have_tty", lambda: True)
    monkeypatch.setattr(applctl, "tty_line", answers("2"))
    assert applctl.pick_one("router", ["a", "b"], "", "which router?") == "b"
    monkeypatch.setattr(applctl, "tty_line", answers(""))
    assert applctl.pick_one("router", ["a", "b"], "a", "which router?") == "a"
    assert applctl.pick_one("router", ["only"], "", "which router?") == "only"
    monkeypatch.setattr(applctl, "have_tty", lambda: False)
    with pytest.raises(BaseException, match="which router"):
        applctl.pick_one("router", ["a", "b"], "", "which router?")


def test_the_first_question_can_quit_and_switching_box_can_go_back(tmp_path, monkeypatch):
    s = tmp_path / "wg-tunnels"
    monkeypatch.setenv("WG_CONFIG_HOME", str(s))
    for name in ("p1", "p2"):
        d = s / "fleet" / "appliances" / name / "puck"
        (d / "gateways").mkdir(parents=True)
        (d / "puck.conf").write_text("")
    from wgt.tpk import menu as tpk_menu
    ran = []
    monkeypatch.setattr(tpk_menu, "tty_line", answers("q"))
    assert tpk_menu.run(lambda w: ran.append(w) or 0) == 0 and ran == []
    monkeypatch.setattr(tpk_menu, "tty_line", answers("2", "p", "b", "1", "1", "", "q"))   # p2; switch, back; status
    assert tpk_menu.run(lambda w: ran.append(w) or 0) == 0
    assert ran == [["p2", "status"]]


def test_a_box_cant_be_named_menu(tmp_path, monkeypatch, capsys):
    """`<tool> menu` opens the menu, so a puck or router named menu (or help, list) couldn't be
    reached: new refuses it."""
    import wgt.tpk as tpk
    import wgt.wrt as wrt
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    for name in ("menu", "help", "list"):
        assert wrt.main(["new", name, "192.168.8.1"]) != 0
        assert tpk.main(["new", name]) != 0
    err = capsys.readouterr().err
    assert "'menu' is one of wrt-ctl's commands" in err and "'menu' is a command word" in err
