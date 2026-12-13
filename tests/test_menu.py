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
    asked = []
    said = iter(["1", "1", "", "2", "", "2", "phone", "", "q"])
    menu.run(lambda: "t", lambda: sections, lambda w: ran.append(w) or 0, "t",
             lambda prompt="": asked.append(prompt) or next(said))
    assert ran == [["y", "phone"]]
    assert asked[2] == "Enter: back to the menu "      # "nothing to choose from" waits, not wiped by the clear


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
        "3", "",                        # switch tunnel: use, which asks the router itself
        "4", "1", "",                   # kill switch on
        "b", "4",                       # back to the topics; Tunnels
        "3", "1", "",                   # remove a tunnel: its first config
        "2", "1", "",                   # add a tunnel on dengar
        "q"))
    rc = wrt_menu.run(lambda w: ran.append(w) or 0)
    assert rc == 0
    assert ran[0] == ["r1", "use"] and ran[1] == ["r1", "killswitch", "on"]
    assert ran[2] in (["r1", "remove", "dengar", "r1"], ["r1", "remove", "dengar", "warp.r1"])
    assert ran[3] == ["r1", "add", "dengar"]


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


def _ctrl_c_soon():
    import signal
    import threading
    threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT)).start()


def test_ctrl_c_ends_a_status_watch_and_the_menu_comes_back(monkeypatch, capsys):
    """Watch status live (Ctrl-C to stop): Ctrl-C ends the watch, not the program, so the
    menu runs on (it was os._exit). Both watches: wrt-ctl's (applctl.watch) and tpk-ctl's."""
    import types

    from wgt.ctl import applctl
    from wgt.tpk import status as tpk_status
    monkeypatch.setattr(menu, "clear", lambda: None)
    watches = {
        "wrt": lambda: applctl.watch(lambda: "drawn", "t", ["1"]),
        "tpk": lambda: tpk_status.Status.status_watch(
            types.SimpleNamespace(cmd_status=lambda: print("drawn"), puck_name="p", gateway_pick=""), False, ["1"]),
    }
    for kind, watch in watches.items():
        assert _watch_through_the_menu(kind, watch), kind


def _watch_through_the_menu(kind, watch) -> bool:
    """Pick the watch in a menu, Ctrl-C it; True if the menu then asked again."""
    ran, back = [], []
    said = iter(["1", "1", ""])

    def main(words):
        _ctrl_c_soon()
        watch()
        ran.append(words)
        return 0

    def secs():
        return [("Everyday — status", [menu.Action("Watch status live", lambda: ["status", "--watch"])])]

    def ask(prompt=""):
        try:
            return next(said)
        except StopIteration:
            back.append(prompt)
            return "q"
    return menu.run(lambda: kind, secs, main, kind, ask) == 0 and ran == [["status", "--watch"]] and bool(back)


def test_use_with_no_tunnel_asks_from_the_routers_own_names(monkeypatch):
    """The router keeps a renamed config's old name and gives a clash a digit, so the
    choices are its names (router.sh names), never worked out from the store."""
    import types

    from wgt.ctl.applctl import Stop
    from wgt.wrt import session
    # dengar.r1 renamed to home.r1 kept wg_dengar; a new r1 got wg_dengar2; wg_mine isn't wrt's
    names = "wg_dengar 1a2b wrt: home.r1 on dengar\nwg_dengar2 3c4d wrt: r1 on dengar\nwg_mine - mine\n"
    box = types.SimpleNamespace(name="r1", run=lambda *a, **k: (0, names), must=lambda rc: None)
    for said, want in (("2", "wg_dengar2"), ("3", "none"), ("wg_dengar", "wg_dengar")):
        monkeypatch.setattr(session, "tty_line", lambda prompt="", said=said: said)
        assert session.Wrt.pick_tunnel(box) == want
    monkeypatch.setattr(session, "tty_line", lambda prompt="": "wg_mine")    # not wrt's: not offered
    with pytest.raises(Stop, match="no tunnel 'wg_mine'"):
        session.Wrt.pick_tunnel(box)


def test_no_controlling_terminal_is_no_menu_even_with_a_pty_on_stdin(monkeypatch):
    """stdin and stdout a pty but /dev/tty won't open (setsid, some IDE runners): every answer
    would read empty and the menu would spin, so the bare run prints help instead."""
    import sys

    monkeypatch.delenv("WGT_NO_MENU", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(menu, "can_ask", lambda: True)
    assert menu.at_terminal()
    monkeypatch.setattr(menu, "can_ask", lambda: False)
    assert not menu.at_terminal()


def test_a_server_forgotten_from_the_menu_leaves_only_what_needs_no_server(store, monkeypatch):
    """The server list is read afresh: once an action forgets the chosen server, its topics
    go (every one would fail) and the title says so; s picks from the servers left."""
    import shutil

    from wgt.ctl import ctlmenu
    from wgt.ctl import menu as ctl_menu
    titles = []
    monkeypatch.setattr(ctl_menu, "choose", lambda ask, title, options: titles.append((title, options)) or
                        ask("choose: "))

    def main(words):
        shutil.rmtree(store / "fleet" / "servers" / "dengar")   # as forget would
        return 0
    monkeypatch.setattr(ctlmenu, "tty_line", answers("1", "1", "1", "", "q"))
    assert ctlmenu.run(main) == 0
    title, options = titles[-1]
    assert "dengar is no longer listed" in title
    assert [text.split()[0] for k, text in options if k.isdigit()] == ["Every"]


def test_wrt_remove_offers_only_the_configs_wireguard_tools_made(store):
    """The sweep's warp.<device>.conf and a hand-placed file aren't a server's: remove would
    ask wgt-ctl about a server named warp."""
    from wgt.wrt import menu as wrt_menu
    c = store / "devices" / "r1" / "config"
    (c / "warp.r1.conf").write_text("[Interface]\nPrivateKey = K\n")
    (c / "nord.conf").write_text("[Interface]\nPrivateKey = K\n")
    keys = [k for k, _ in wrt_menu._configs("r1")()]
    assert sorted(keys) == ["dengar r1", "dengar warp.r1"]


def test_a_status_watch_ended_by_ctrl_c_is_a_clean_exit(monkeypatch):
    """wrt-ctl <router> status --watch: after the watch (Ctrl-C), it went on to the usage
    check and died with exit 1, the menu's Watch status live included."""
    import wgt.wrt as wrt
    monkeypatch.setattr(wrt.WrtCmds, "load", lambda self, name: setattr(self, "name", name))
    monkeypatch.setattr(wrt, "watch", lambda draw, title, rest: None)
    assert wrt.dispatch(["r1", "status", "--watch"], "/nonexistent") == 0
    assert wrt.dispatch(["r1", "status", "--watch", "3"], "/nonexistent") == 0
