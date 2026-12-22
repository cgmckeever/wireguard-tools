"""The store's appliances (wgt/ctl/home.py): fleet/appliances/<name>/ with a role folder
each (puck/, router/) and one wifi.conf; and the one-time move from fleet/pucks/ and
fleet/openwrt/, merging a box that was in both."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from wgt.ctl import home


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    return tmp_path / "wg-tunnels"


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_paths_and_roles(store):
    put(store / "fleet" / "appliances" / "gl" / "puck" / "puck.conf", "")
    put(store / "fleet" / "appliances" / "gl" / "router" / "router.conf", "")
    put(store / "fleet" / "appliances" / "pi" / "puck" / "puck.conf", "")
    put(store / "fleet" / "appliances" / "tm" / "router" / "router.conf", "")
    (store / "fleet" / "appliances" / "empty").mkdir()
    assert home.with_role("puck") == ["gl", "pi"]
    assert home.with_role("router") == ["gl", "tm"]
    assert home.appliance_wifi("gl") == str(store / "fleet" / "appliances" / "gl" / "wifi.conf")


def test_move_merges_a_box_in_both(store):
    old = store / "fleet"
    put(old / "pucks" / "pi" / "puck.conf", "P")
    put(old / "pucks" / "pi" / "gateways" / "bossk.conf", "G")
    put(old / "pucks" / "both" / "puck.conf", "P2")
    put(old / "pucks" / "both" / "wifi.conf", "# puck's\nHome::secret12\nCafe::\n")
    put(old / "openwrt" / "both" / "wifi.conf", "# router's\nHome::secret12\nHotel::\n")
    put(old / "openwrt" / "tm" / "router.conf", "R")
    put(old / "openwrt" / "tm" / "wifi.conf", "Home::other123\n")
    put(old / "openwrt" / "tm" / "backups" / "b.tar.gz", "B")
    said = home.migrate_appliances()
    a = store / "fleet" / "appliances"
    assert (a / "pi" / "puck" / "puck.conf").read_text() == "P"
    assert (a / "pi" / "puck" / "gateways" / "bossk.conf").read_text() == "G"
    assert (a / "tm" / "router" / "router.conf").read_text() == "R"
    assert (a / "tm" / "router" / "backups" / "b.tar.gz").read_text() == "B"
    assert (a / "tm" / "wifi.conf").read_text() == "Home::other123\n"
    # both: one list, the puck's first, the router's new network added; no router/ (no router.conf)
    assert (a / "both" / "wifi.conf").read_text() == "# puck's\nHome::secret12\nCafe::\nHotel::\n"
    assert not (a / "both" / "router").exists()
    assert not (old / "pucks").exists() and not (old / "openwrt").exists()
    assert any("added Hotel" in line for line in said)
    assert home.migrate_appliances() == []            # once


def test_move_keeps_a_list_whose_password_differs(store):
    put(store / "fleet" / "pucks" / "x" / "wifi.conf", "Home::first1234\n")
    put(store / "fleet" / "pucks" / "x" / "puck.conf", "")
    put(store / "fleet" / "openwrt" / "x" / "wifi.conf", "Home::second123\n")
    put(store / "fleet" / "openwrt" / "x" / "router.conf", "")
    said = home.migrate_appliances()
    box = store / "fleet" / "appliances" / "x"
    assert (box / "wifi.conf").read_text() == "Home::first1234\n"
    assert (box / "wifi.conf.router-was").read_text() == "Home::second123\n"
    assert any("another password" in line for line in said)


def test_move_never_overwrites(store):
    put(store / "fleet" / "appliances" / "x" / "puck" / "puck.conf", "NEW")
    put(store / "fleet" / "pucks" / "x" / "puck.conf", "OLD")
    said = home.migrate_appliances()
    assert (store / "fleet" / "appliances" / "x" / "puck" / "puck.conf").read_text() == "NEW"
    assert (store / "fleet" / "pucks" / "x" / "puck.conf").read_text() == "OLD"
    assert any("is there already" in line for line in said)


def test_readme_block_keeps_the_persons_notes(store):
    from wgt.ctl import appliance
    put(store / "fleet" / "appliances" / "gl" / "puck" / "puck.conf", "")
    put(store / "fleet" / "appliances" / "gl" / "puck" / "gateways" / "bossk.conf", "")
    put(store / "fleet" / "appliances" / "gl" / "router" / "router.conf", "")
    found = appliance.parse("MODEL=GL.iNet GL-AR300M16\nOS=OpenWrt 25.12.6 (ath79/generic)\n"
                            "PORTS=2: one LAN, and the wan port (eth1) for a wired uplink\nJUNK=x\n")
    path = appliance.update_readme("gl", found, "wrt-ctl check", now=0)
    text = Path(path).read_text()
    assert text.startswith("# gl\n") and appliance.MARK in text
    assert "| Model | GL.iNet GL-AR300M16 |" in text
    assert "| Roles | puck (`tpk-ctl gl`; gateways: bossk), router (`wrt-ctl gl`) |" in text
    mine = "# gl\n\nIn the hall closet.\n"
    Path(path).write_text(mine + "\n" + appliance.MARK + text.split(appliance.MARK, 1)[1])
    appliance.update_readme("gl", {"MODEL": "other"}, "tpk-ctl check", now=0)
    again = Path(path).read_text()
    assert again.startswith(mine) and again.count(appliance.MARK) == 1
    assert "| Model | other |" in again and "GL-AR300M16" not in again
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_move_leaves_symlinks_and_says_so(store, tmp_path):
    outside = tmp_path / "elsewhere"
    put(outside / "puck.conf", "MINE")
    (store / "fleet" / "pucks").mkdir(parents=True)
    (store / "fleet" / "pucks" / "lnk").symlink_to(outside)
    said = home.migrate_appliances()
    assert (outside / "puck.conf").read_text() == "MINE"           # its target untouched
    assert (store / "fleet" / "pucks" / "lnk").is_symlink()
    assert any("not a folder" in line for line in said)


def test_dry_run_moves_nothing(store):
    put(store / "fleet" / "pucks" / "x" / "puck.conf", "P")
    said = home.migrate_appliances(dry=True)
    assert (store / "fleet" / "pucks" / "x" / "puck.conf").exists()
    assert not (store / "fleet" / "appliances").exists()
    assert said == ["[dry-run] would move fleet/pucks/x/ to fleet/appliances/x/ (puck)"]


def test_a_kept_list_never_overwrites_another(store):
    put(store / "fleet" / "appliances" / "x" / "wifi.conf", "Home::first1234\n")
    put(store / "fleet" / "appliances" / "x" / "wifi.conf.router-was", "EARLIER")
    put(store / "fleet" / "openwrt" / "x" / "wifi.conf", "Home::second123\n")
    put(store / "fleet" / "openwrt" / "x" / "router.conf", "")
    home.migrate_appliances()
    box = store / "fleet" / "appliances" / "x"
    assert (box / "wifi.conf.router-was").read_text() == "EARLIER"
    assert (box / "wifi.conf.router-was.2").read_text() == "Home::second123\n"


def test_moved_files_are_private(store):
    put(store / "fleet" / "pucks" / "x" / "gateways" / "g.conf", "G")
    os.chmod(store / "fleet" / "pucks" / "x" / "gateways", 0o755)
    os.chmod(store / "fleet" / "pucks" / "x" / "gateways" / "g.conf", 0o644)
    home.migrate_appliances()
    gw = store / "fleet" / "appliances" / "x" / "puck" / "gateways"
    assert oct(gw.stat().st_mode & 0o777) == "0o700"
    assert oct((gw / "g.conf").stat().st_mode & 0o777) == "0o600"


def test_an_unedited_old_fleet_readme_becomes_the_current_one(store):
    import subprocess
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    old = subprocess.run(["git", "-C", repo, "show", "3ce57b2:./wgt/ctl/readmes/fleet.md"],
                         capture_output=True, text=True)
    if old.returncode:
        pytest.skip("no git history here")
    put(store / "fleet" / "README-tools.md", old.stdout)
    home.make_dir(str(store / "fleet" / "appliances"))
    now = (store / "fleet" / "README-tools.md").read_text()
    assert "appliances/<name>/" in now and "pucks/<puck>/" not in now
    put(store / "fleet" / "README-tools.md", old.stdout + "my note\n")      # edited: kept
    home.write_readmes()
    assert (store / "fleet" / "README-tools.md").read_text().endswith("my note\n")


def test_ap_conf_lines(tmp_path):
    """ap.conf: name::password lines, a band at the end, one ap_radios= line; checked here
    before the box sees them (a band isn't counted in the password's length)."""
    from wgt.tpk.core import Stop, read_list
    f = tmp_path / "ap.conf"
    f.write_text("# mine\nhome::12345678@5g\nap_radios=0,1\nguest::\n")
    assert read_list(str(f), "none", bands=True) == "home::12345678@5g\nap_radios=0,1\nguest::"
    for bad in ("home::1234567@5g\n", "ap_radios=one two\n", "home::pass\tword\n", "::12345678\n"):
        f.write_text(bad)
        with pytest.raises(Stop):
            read_list(str(f), "none", bands=True)
    f.write_text("ap_radios=0\n")
    with pytest.raises(Stop):
        read_list(str(f), "none")          # wifi.conf has no ap_radios


def test_wifi_conf_captive_line(tmp_path):
    """wifi.conf: a captive=on|off line sets Travelmate's captive-portal handling (on by
    default, with no line or no file); it's checked, and never sent as a network."""
    from wgt.ctl.applctl import wifi_captive
    from wgt.tpk.core import Stop, read_list
    f = tmp_path / "wifi.conf"
    assert wifi_captive(str(f)) == "1"
    f.write_text("home::12345678\nguest::\n")
    assert wifi_captive(str(f)) == "1"
    f.write_text("home::12345678\ncaptive=off\nguest::\n")
    assert read_list(str(f), "none") == "home::12345678\nguest::"
    assert wifi_captive(str(f)) == "0"
    f.write_text("captive=off\ncaptive=on\n")
    assert wifi_captive(str(f)) == "1"
    f.write_text("captive=no\n")
    with pytest.raises(Stop, match="captive=on or captive=off"):
        read_list(str(f), "none")
    f.write_text("captive=off\n")
    with pytest.raises(Stop):
        read_list(str(f), "none", bands=True)     # ap.conf has no captive line


def test_wifi_steps_send_the_captive_setting(store):
    """wifi sync and wifi add send WIFI_CAPTIVE from the box's wifi.conf (both tools'
    steps go through applwifi)."""
    from wgt.ctl import applwifi

    class FakeBox:
        extra, dry, sent = {}, True, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            self.sent.append((step, self.extra.get("WIFI_CAPTIVE"), self.extra.get("WIFI_LIST")))
            return 0, ""
        def box_takes_over(self): return True
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    box = FakeBox()
    put(store / "fleet" / "appliances" / "b1" / "wifi.conf", "home::12345678\n")
    applwifi.cmd_wifi(box, ["sync"])
    put(store / "fleet" / "appliances" / "b1" / "wifi.conf", "home::12345678\ncaptive=off\n")
    applwifi.cmd_wifi(box, ["sync"])
    assert box.sent == [("wifi-sync", "1", "home::12345678"),
                        ("wifi-sync", "0", "home::12345678")]      # the line itself isn't sent


def test_wifi_add_puts_the_network_first_in_wifi_conf_then_pushes_the_list(store, monkeypatch):
    """The box and wifi.conf stay the same: added first (the most preferred), a line it had
    replaced (a new password), then a sync; comments stay; mode 600."""
    from wgt.ctl import applwifi

    class FakeBox:
        extra, dry, sent = {}, False, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            self.sent.append((step, self.extra.get("WIFI_LIST")))
            return 0, ""
        def box_takes_over(self): return False
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    f = store / "fleet" / "appliances" / "b1" / "wifi.conf"
    put(f, "# mine\n\nhome::12345678\n!cafe::oldpassword\n")
    monkeypatch.setattr(applwifi, "wifi_password", lambda name, open_: "newpassword")
    box = FakeBox()
    applwifi.cmd_wifi(box, ["add", "cafe"])
    assert f.read_text() == "# mine\n\ncafe::newpassword\nhome::12345678\n"
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert box.sent == [("wifi-sync", "cafe::newpassword\nhome::12345678")]
    g = store / "fleet" / "appliances" / "b2" / "wifi.conf"
    put(g, "# only comments\n\n")
    applwifi.add_network(str(g), "x", "")
    assert g.read_text() == "# only comments\nx::\n"


def test_wifi_add_and_on_off_ask_about_travelmate_before_wifi_conf_changes(store, monkeypatch):
    """A no to Travelmate's takeover leaves wifi.conf as it was (it used to be written first,
    and the next sync pushed it unasked); a yes asks once. wifi add --open checks the name."""
    from wgt.ctl import applwifi
    from wgt.tpk.core import Stop

    class FakeBox:
        extra, dry, sent = {}, False, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            self.sent.append(step)
            return 0, "LuCI-net\n" if step == "wifi-foreign" else ""
        def box_takes_over(self): return True
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    f = store / "fleet" / "appliances" / "b1" / "wifi.conf"
    put(f, "home::12345678\n")
    monkeypatch.delenv("WRT_YES", raising=False)
    monkeypatch.delenv("TPK_YES", raising=False)
    said = []
    monkeypatch.setattr(applwifi, "ask_yes", lambda q: said.append(q) or False)
    for args in (["add", "cafe", "--open"], ["off", "home"]):
        with pytest.raises(Stop, match="as it was"):
            applwifi.cmd_wifi(FakeBox(), args)
        assert f.read_text() == "home::12345678\n", args
    monkeypatch.setattr(applwifi, "ask_yes", lambda q: said.append(q) or True)
    said.clear()
    box = FakeBox()
    box.sent = []
    applwifi.cmd_wifi(box, ["add", "cafe", "--open"])
    assert len(said) == 1 and box.sent == ["wifi-foreign", "wifi-sync"]
    for bad in ("a::b", "#guest", "!guest"):
        with pytest.raises(Stop, match="can't be in a list"):
            applwifi.cmd_wifi(FakeBox(), ["add", bad, "--open"])
    assert f.read_text() == "cafe::\nhome::12345678\n"


def test_a_network_marked_off_is_read_and_sent_as_it_is(tmp_path):
    """wifi.conf: a line starting with ! is a network kept on the box, never joined; its name
    and password are checked as any line's, and it's sent with its mark."""
    from wgt.tpk.core import Stop, read_list
    f = tmp_path / "wifi.conf"
    f.write_text("home::12345678\n!hotel::\n")
    assert read_list(str(f), "none") == "home::12345678\n!hotel::"
    f.write_text("!hotel::short\n")
    with pytest.raises(Stop, match="line 1"):
        read_list(str(f), "none")
    f.write_text("!MomsHouse::hunter2hunter2\n")
    with pytest.raises(Stop, match="published"):
        read_list(str(f), "none")


def test_wifi_on_and_off_mark_the_line_then_sync(store):
    """wifi off <name> marks its wifi.conf line with !, wifi on takes the mark off; the rest
    of the file stays as it was (comments, order, captive=), and each then syncs the list."""
    from wgt.ctl import applwifi
    from wgt.tpk.core import Stop

    class FakeBox:
        extra, dry, sent = {}, False, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            self.sent.append((step, self.extra.get("WIFI_LIST")))
            return 0, ""
        def box_takes_over(self): return False
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    f = store / "fleet" / "appliances" / "b1" / "wifi.conf"
    put(f, "# mine\nhome::12345678\ncaptive=off\nhotel::\n")
    os.chmod(f, 0o600)
    box = FakeBox()
    applwifi.cmd_wifi(box, ["off", "hotel"])
    assert f.read_text() == "# mine\nhome::12345678\ncaptive=off\n!hotel::\n"
    assert box.sent == [("wifi-sync", "home::12345678\n!hotel::")]
    assert os.stat(f).st_mode & 0o777 == 0o600
    applwifi.cmd_wifi(box, ["off", "hotel"])          # again: no change, still syncs
    applwifi.cmd_wifi(box, ["on", "hotel"])
    assert f.read_text() == "# mine\nhome::12345678\ncaptive=off\nhotel::\n"
    with pytest.raises(Stop, match="isn't in"):
        applwifi.cmd_wifi(box, ["off", "nowhere"])


def test_wifi_edit_says_what_a_sync_does_to_the_uplink_and_keeps_off_what_the_list_refuses(capsys):
    """The network the box is on now: removing it says "once it's off it" (the sync keeps
    the station till then), disabling it or a new password says careful. A box network the
    list refuses (a short key, a name a line would misread) can't be kept. Quitting with
    changes asks; Ctrl-D at a password goes back."""
    from wgt.ctl.applwifi import box_networks, edit_menu

    def answers(*said):
        it = iter(said)
        return lambda prompt: next(it)

    have, _ = box_networks("WIFI\t1\t1\tlobby::12345678\nWIFI\t1\t0\tweak::1234\nWIFI\t1\t0\t#free::\n")
    text = "lobby::12345678\n"
    _, said, _ = edit_menu(text, have, answers("1", "2", "s"), answers(), "fruit")              # remove lobby
    assert "fruit: 'lobby': removed once it's off it (it's the router's uplink now)" in said
    _, said, _ = edit_menu(text, have, answers("1", "1", "s"), answers(), "fruit")              # disable lobby
    assert any("enabled → disabled (it's the router's uplink now: it stays connected till it isn't)" in x for x in said)
    _, said, _ = edit_menu(text, have, answers("1", "3", "1", "s"), answers("87654321"), "fruit")
    assert any("new password (careful: it's the router's uplink now; a wrong one cuts it off)" in x for x in said)
    capsys.readouterr()
    new, said, _ = edit_menu(text, have, answers("2", "1", "3", "1", "s"), answers(), "fruit")   # keep weak, #free
    assert new == text and "stays off the list" in capsys.readouterr().out
    assert edit_menu(text, have, answers("1", "1", "q", "2", "q", "1"), answers())[2] == "quit"  # asked, back, quit

    def ctrl_d(prompt):
        raise EOFError
    _, said, _ = edit_menu(text, have, answers("1", "3", "1", "s"), ctrl_d, "fruit")   # back, no traceback
    assert not any("new password" in x for x in said)


def test_a_list_line_that_would_read_as_something_else_is_refused():
    from wgt.ctl.applctl import network_problem
    for name in ("#cafe", "!guest", "a::b", " lead", "trail "):
        assert "can't be in a list" in network_problem(name, ""), name
    assert network_problem("Cafe: Guest", "") == ""


def test_wifi_edit_shows_wifi_conf_the_router_and_what_a_sync_does(capsys):
    """wifi edit's menu (edit_menu): wifi.conf is the list, in its order: each network with
    wifi.conf's state (enabled, disabled), the router's now (enabled, disabled, not configured;
    connected) and what a sync does there (add it, remove it, enable it, disable it, new
    password; blank: it matches). One only the router has follows, "not listed": a sync removes
    it unless it's kept. A number: 1) enable/disable 2) remove 3) new password 4) use the
    router's (when it differs) b) back (a router-only one: 1) keep it b) back); a) add (1) a
    password, 2) open); r) start over from the router's list; s) sync; q) quit. Comments and
    captive= stay; networks fill the network lines in the list's order, any more after the
    last. What changes: wifi.conf's, then the router's."""
    from wgt.ctl.applwifi import box_networks, edit_menu

    def answers(*said):
        it = iter(said)
        return lambda prompt: next(it)

    have, notes = box_networks("WIFI\t1\t1\thome::12345678\nWIFI\t0\t0\tritz::hotelpass\n"
                               "WIFI\t1\t0\tritz::hotelpass\nNOTE\tx: no station\n")
    assert sorted(have) == ["home", "ritz"] and not have["ritz"].off and notes == ["x: no station"]
    have, _ = box_networks("WIFI\t1\t1\thome::12345678\nWIFI\t0\t0\tritz::hotelpass\n")
    text = "# mine\nhome::12345678\ncaptive=off\n!cafe::\n"
    # cafe enabled; ritz (the router's only) looked at, not kept; nonsense; add dagobah; sync
    new, said, end = edit_menu(text, have, answers("2", "1", "3", "b", "zz", "a", "dagobah", "1", "s"),
                               answers("swamp-planet"), "fruit")
    assert end == "push"
    assert new == "# mine\nhome::12345678\ncaptive=off\ncafe::\ndagobah::swamp-planet\n"
    assert said == ["wifi.conf: 'cafe': disabled → enabled", "wifi.conf: 'dagobah': added, enabled",
                    "fruit: 'cafe': added, enabled", "fruit: 'dagobah': added, enabled", "fruit: 'ritz': removed"]
    new, said, end = edit_menu(text, have, answers("3", "1", "s"), answers(), "fruit")          # ritz kept
    assert new == "# mine\nhome::12345678\ncaptive=off\n!cafe::\n!ritz::hotelpass\n"
    assert said == ["wifi.conf: 'ritz': added, disabled", "fruit: 'cafe': added, disabled"]
    assert edit_menu(text, have, answers("1", "1", "q", "1"), answers()) == (text, [], "quit")   # quit asks
    new, said, _ = edit_menu(text, {}, answers("1", "3", "2", "s"), answers())
    assert new == "# mine\nhome::\ncaptive=off\n!cafe::\n" and said[0] == "wifi.conf: 'home': new password"
    assert edit_menu("", {}, answers("a", "x", "1", "s"), answers("short"))[1] == []      # won't do: not added
    # enabled on the router, disabled in wifi.conf: both shown, and what a sync does
    have, _ = box_networks("WIFI\t1\t0\tbespin::12345678\n")
    capsys.readouterr()
    new, said, _ = edit_menu("!bespin::12345678\n", have, answers("s"), answers(), "fruit")
    shown = capsys.readouterr().out
    assert ("                 wifi.conf  router now  on sync\n"
            "  1) bespin      disabled   enabled     disable it\n") in shown
    assert "r) start over from the router's list" in shown and "q) quit\n" in shown
    edit_menu("!bespin::12345678\n", have, answers("q"), answers(), "p1", "puck")      # a puck says so
    shown = capsys.readouterr().out
    assert "puck now" in shown and "the puck's list" in shown and "router" not in shown
    assert said == ["fruit: 'bespin': enabled → disabled"] and new == "!bespin::12345678\n"
    # the router's for one (4), or its whole list (r)
    new, said, _ = edit_menu("!bespin::12345678\n", have, answers("1", "4", "s"), answers(), "fruit")
    assert new == "bespin::12345678\n" and said == ["wifi.conf: 'bespin': disabled → enabled"]
    have, _ = box_networks("WIFI\t1\t0\tbespin::12345678\nWIFI\t0\t0\tritz::hotelpass\n")
    capsys.readouterr()
    new, said, _ = edit_menu("!bespin::12345678\ncafe::\n", have, answers("r", "s"), answers(), "fruit")
    shown = capsys.readouterr().out
    assert "q) quit, changes lost" in shown
    assert new == "bespin::12345678\n!ritz::hotelpass\n"
    assert said == ["wifi.conf: 'bespin': disabled → enabled", "wifi.conf: 'cafe': removed",
                    "wifi.conf: 'ritz': added, disabled"]
    # only the order differs: said under the list, and synced
    have, _ = box_networks("WIFI\t1\t0\ta::12345678\nWIFI\t1\t0\tb::12345678\n")
    capsys.readouterr()
    new, said, _ = edit_menu("b::12345678\na::12345678\n", have, answers("s"), answers(), "fruit")
    shown = capsys.readouterr().out
    assert "(the router has them in another order; sync puts them in this one)" in shown
    assert said == ["fruit: the order, to wifi.conf's"]
    capsys.readouterr()
    assert edit_menu("a::12345678\nb::12345678\n", have, answers("s"), answers(), "fruit")[1] == []
    assert "r) start over" not in capsys.readouterr().out                            # all matches


def test_wifi_edit_sync_saves_then_makes_the_box_exactly_the_list(store, monkeypatch):
    """s: changes shown, 1) yes, then wifi.conf written and wifi-sync sent with WIFI_EXACT=1
    (no takeover question: the list is the whole of it); 2) no: nothing; a sync with no
    networks left is refused."""
    import getpass

    from wgt.ctl import applwifi
    from wgt.tpk.core import Stop

    def answers(*said):
        it = iter(said)
        return lambda *a: next(it)

    class FakeBox:
        extra, dry, sent = {}, False, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            if step == "wifi-export":
                return 0, "WIFI\t0\t0\tritz::hotelpass\n"
            self.sent.append((step, self.extra.get("WIFI_LIST"), self.extra.get("WIFI_EXACT")))
            return 0, ""
        def box_takes_over(self): return True
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    f = store / "fleet" / "appliances" / "b1" / "wifi.conf"
    put(f, "home::12345678\n")
    monkeypatch.setattr(applwifi, "have_tty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", answers())
    box = FakeBox()
    monkeypatch.setattr(applwifi, "tty_line", answers("2", "1", "s", "2"))     # ritz kept; sync; no
    with pytest.raises(Stop):
        applwifi.cmd_wifi(box, ["edit"])
    assert f.read_text() == "home::12345678\n" and box.sent == []
    monkeypatch.setattr(applwifi, "tty_line", answers("2", "1", "s", "1"))
    applwifi.cmd_wifi(box, ["edit"])
    assert f.read_text() == "home::12345678\n!ritz::hotelpass\n"
    assert box.sent == [("wifi-sync", "home::12345678\n!ritz::hotelpass", "1")] and box.extra["WIFI_EXACT"] == ""
    monkeypatch.setattr(applwifi, "tty_line", answers("1", "2", "1", "2", "s"))
    with pytest.raises(Stop, match="no networks left to push"):
        applwifi.cmd_wifi(box, ["edit"])


def test_wifi_edit_names_what_the_export_says_a_sync_deletes_besides(store, monkeypatch, capsys):
    """GONE lines (a router's own entry with no station, a station no entry names): shown as a
    note, and in what changes; with nothing else to change, the sync still has that to do."""
    from wgt.ctl import applwifi

    class FakeBox:
        extra, dry, sent = {}, False, []
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False):
            if step == "wifi-export":
                return 0, "WIFI\t1\t0\thome::12345678\nGONE\tthe router's own station cafe ('Cafe')\n"
            self.sent.append(step)
            return 0, ""
        def box_takes_over(self): return True
        def must(self, rc): assert rc == 0
        def example(self, name): return name

    put(store / "fleet" / "appliances" / "b1" / "wifi.conf", "home::12345678\n")
    monkeypatch.setattr(applwifi, "have_tty", lambda: True)
    replies = iter(["s", "1"])
    monkeypatch.setattr(applwifi, "tty_line", lambda *a: next(replies))
    box = FakeBox()
    applwifi.cmd_wifi(box, ["edit"])
    shown = capsys.readouterr().out
    assert "note: on b1, not a network in the list: the router's own station cafe ('Cafe') (a sync removes it)" in shown
    assert "  b1: the router's own station cafe ('Cafe'): removed" in shown and box.sent == ["wifi-sync"]


def test_wifi_remove_takes_one_out_of_the_list_too_but_all_only_off_the_box(store):
    """wifi remove <name>: off the box, then its line out of wifi.conf (a later sync can't bring
    it back); the box refusing leaves the file. all: the box only, the list kept."""
    from wgt.ctl import applwifi
    from wgt.tpk.core import Stop

    class FakeBox:
        extra, dry, rc = {}, False, 0
        def box_name(self): return "b1"
        def box_kind(self): return "router"
        def box_step(self, step, capture=False): return self.rc, ""
        def must(self, rc):
            if rc:
                raise Stop(rc, "refused")

    f = store / "fleet" / "appliances" / "b1" / "wifi.conf"
    put(f, "home::12345678\n!hotel::\ncafe::\n")
    box = FakeBox()
    applwifi.cmd_wifi(box, ["remove", "hotel"])
    assert f.read_text() == "home::12345678\ncafe::\n"
    box.rc = 1
    with pytest.raises(Stop):
        applwifi.cmd_wifi(box, ["remove", "cafe"])
    assert f.read_text() == "home::12345678\ncafe::\n"
    box.rc = 0
    applwifi.cmd_wifi(box, ["remove", "all"])
    assert f.read_text() == "home::12345678\ncafe::\n"


def test_wifi_edit_needs_a_terminal(store, monkeypatch):
    from wgt.ctl import applwifi
    from wgt.tpk.core import Stop
    monkeypatch.setattr(applwifi, "have_tty", lambda: False)

    class FakeBox:
        extra, dry = {}, False
        def box_name(self): return "b1"

    with pytest.raises(Stop, match="run it at a terminal"):
        applwifi.cmd_wifi(FakeBox(), ["edit"])


def test_an_examples_sample_line_with_a_password_is_refused(tmp_path):
    """M11: a list copied from the example, its sample left in, would use a published password."""
    from wgt.tpk.core import Stop, read_list
    f = tmp_path / "ap.conf"
    for line in ("home-wifi::correct horse battery", "MomsHouse::hunter2hunter2"):
        f.write_text(line + "\n")
        with pytest.raises(Stop, match="published"):
            read_list(str(f), "none", bands=True)
    example = (Path(__file__).resolve().parent.parent / "appliances" / "ap.conf.example").read_text()
    f.write_text(example)
    assert read_list(str(f), "none", bands=True) == ""      # the example lists nothing until edited


def test_readme_says_when_a_box_was_set_up_and_when_each_code_last_went_on(store, tmp_path, capsys):
    """One row per role's code (a box with both can have one old), set up once, and a check
    carries them over."""
    from wgt.ctl import appliance
    repo = tmp_path / "repo"
    repo.mkdir()
    assert appliance.commit(str(repo)) == ""
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
           "-c", "core.hooksPath=/dev/null"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    head = subprocess.run([*git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    day = 86400
    put(store / "fleet" / "appliances" / "gl" / "README.md", "# gl\n\nIn the hall closet.\n")
    appliance.note_setup("gl", now=10 * day)
    appliance.note_code("gl", "router", "wrt-ctl sync", str(repo), now=11 * day)
    (repo / "new").write_text("")
    appliance.note_code("gl", "puck", "tpk-ctl update", str(repo), now=12 * day)
    appliance.note_setup("gl", now=20 * day)
    path = Path(appliance.update_readme("gl", {"MODEL": "GL"}, "wrt-ctl check", now=21 * day))
    when = lambda d: time.strftime("%Y-%m-%d %H:%M", time.localtime(d * day))             # noqa: E731
    text = path.read_text()
    assert text.startswith("# gl\n\nIn the hall closet.\n") and text.count(appliance.MARK) == 1
    assert text.split("|---|---|\n")[1].split("\n\n")[0].splitlines() == [
        "| Model | GL |", f"| Set up | {when(10)[:10]} |", f"| Router code | {when(11)}, {head}, by wrt-ctl sync |",
        f"| Puck code | {when(12)}, {head} + edits, by tpk-ctl update |", f"| Checked | {when(21)} by wrt-ctl check |"]
    appliance.forget_code("gl", "puck")
    assert "Puck code" not in path.read_text() and "Router code" in path.read_text()
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere.md")
    appliance.note_code("gl", "puck", "tpk-ctl update", str(repo))               # a warning, not a failure
    assert "README.md wasn't updated" in capsys.readouterr().err


def test_notes_below_the_block_are_kept_and_a_symlink_is_left_alone(store, tmp_path):
    """M15: the block is between its mark and its end mark; what's below the end is the
    person's too. A README that's a symlink isn't replaced."""
    from wgt.ctl import appliance
    from wgt.errors import WgtError
    (store / "fleet" / "appliances" / "gl").mkdir(parents=True, exist_ok=True)
    found = {"MODEL": "GL.iNet GL-AR300M16", "OS": "OpenWrt 25.12.6"}
    path = Path(appliance.update_readme("gl", found, "wrt-ctl check", now=0))
    text = path.read_text()
    path.write_text("# gl\n\nabove\n\n" + text.split("# gl\n", 1)[1].split(appliance.MARK, 1)[0].strip() + "\n\n"
                    + appliance.MARK + text.split(appliance.MARK, 1)[1] + "\nbelow: my notes\n")
    appliance.update_readme("gl", {"MODEL": "other"}, "tpk-ctl check", now=0)
    again = path.read_text()
    assert "above" in again and again.rstrip().endswith("below: my notes") and "| Model | other |" in again
    assert again.count(appliance.MARK) == 1 and again.count(appliance.END) == 1
    real = tmp_path / "elsewhere.md"
    real.write_text("mine\n")
    path.unlink()
    path.symlink_to(real)
    with pytest.raises(WgtError, match="symlink"):
        appliance.update_readme("gl", found, "wrt-ctl check", now=0)
    assert path.is_symlink() and real.read_text() == "mine\n"


@pytest.mark.parametrize("line", ["X=a&b", "X=a|b", "X=$(id)", "X=a;b", "X=(a)"])
def test_a_bare_settings_value_with_a_shell_metacharacter_is_refused(tmp_path, line):
    """M15: a bare value is plain words only; the rest takes quotes (the box's shell would
    run them if the file were ever sourced by hand)."""
    from wgt.ctl.applctl import Stop, read_settings
    f = tmp_path / "x.conf"
    f.write_text(line + "\n")
    with pytest.raises(Stop):
        read_settings(str(f))
    f.write_text('X="a&b"\n')
    assert read_settings(str(f)) == {"X": "a&b"}


@pytest.mark.parametrize("value", ["plain", 'say "hi"', "a$b", "back`tick", "it's", "C:\\path"])
def test_a_saved_setting_reads_back_as_it_was(tmp_path, value):
    """L1: save_setting quotes so read_settings reads the same value back."""
    from wgt.ctl.applctl import read_settings, save_setting
    f = tmp_path / "x.conf"
    f.write_text("# mine\n")
    save_setting(str(f), "X", value)
    assert read_settings(str(f)) == {"X": value}


def test_a_secret_looking_settings_value_isnt_logged(tmp_path, capsys):
    from wgt.ctl.applctl import save_setting
    f = tmp_path / "x.conf"
    f.write_text("")
    save_setting(str(f), "CF_TOKEN", "s3cret-token")
    save_setting(str(f), "WGT_SERVER", "bossk")
    err = capsys.readouterr().err
    assert "s3cret-token" not in err and "saved CF_TOKEN in" in err and 'WGT_SERVER="bossk"' in err


def test_a_value_no_quoting_reads_back_stops(tmp_path):
    from wgt.ctl.applctl import Stop, save_setting
    f = tmp_path / "x.conf"
    f.write_text("")
    with pytest.raises(Stop):
        save_setting(str(f), "X", "it's $x")


def test_save_setting_replaces_the_file_whole_keeping_its_mode_and_a_symlink(tmp_path, monkeypatch):
    """L1 (review 1795897640): written beside it and renamed over it, so a failed write leaves
    the old file whole; a 0600 file stays 0600, and a symlinked one stays a symlink."""
    import os

    from wgt.ctl import applctl
    real = tmp_path / "real.conf"
    real.write_text('# mine\nWGT_SERVER="bossk"\n')
    real.chmod(0o600)
    link = tmp_path / "puck.conf"
    link.symlink_to(real)
    applctl.save_setting(str(link), "WGT_SERVER", "boba")
    assert link.is_symlink() and real.read_text() == '# mine\nWGT_SERVER="boba"\n'
    assert real.stat().st_mode & 0o777 == 0o600 and not (tmp_path / "real.conf.new").exists()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        applctl.save_setting(str(link), "WGT_SERVER", "dengar")
    assert real.read_text() == '# mine\nWGT_SERVER="boba"\n' and not (tmp_path / "real.conf.new").exists()
