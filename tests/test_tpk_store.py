"""tpk-ctl's settings in ~/wg-tunnels/fleet/appliances/<puck>/puck/ (only the local commands:
nothing here reaches a puck or a gateway)."""

import os
import re
import subprocess
from pathlib import Path

import pytest

TPK = Path(__file__).resolve().parent.parent / "bin" / "tpk-ctl"


def tpk(store, *args):
    env = dict(os.environ, WG_CONFIG_HOME=str(store))
    return subprocess.run([str(TPK), *args], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, start_new_session=True)   # no terminal to ask on


def mode(path):
    return oct(path.stat().st_mode & 0o777)


def test_new_makes_a_private_puck_folder(tmp_path):
    store = tmp_path / "wg-tunnels"
    r = tpk(store, "new", "home", "--wifi")
    assert r.returncode == 0, r.stderr
    box = store / "fleet" / "appliances" / "home"
    puck = box / "puck"
    assert (puck / "puck.conf").is_file() and (box / "wifi.conf").is_file()
    assert mode(store / "fleet" / "appliances") == mode(box) == mode(puck) == "0o700"
    assert mode(puck / "puck.conf") == mode(box / "wifi.conf") == "0o600"
    assert tpk(store, "new", "home").returncode != 0          # never over an existing one


def test_pucks_and_gateways_come_from_the_folders(tmp_path):
    store = tmp_path / "wg-tunnels"
    for name in ("home", "mom"):
        assert tpk(store, "new", name).returncode == 0
    gw = store / "fleet" / "appliances" / "mom" / "puck" / "gateways"
    gw.mkdir()
    (gw / "dengar.conf").write_text('TPK_ROUTING="wgt"\nWGT_SERVER="dengar"\n')
    r = tpk(store, "mom", "gateway")
    assert r.returncode == 0, r.stderr
    assert "dengar" in r.stdout and "mom" in r.stderr
    r = tpk(store, "nobody", "gateway")
    assert r.returncode != 0 and "home mom" in r.stderr     # the configured pucks, by folder


@pytest.mark.parametrize("store", ["relative/dir", "~/wg-tunnels"])
def test_a_store_that_isnt_absolute_is_refused(store):
    r = tpk(store, "new", "home")
    assert r.returncode != 0 and "absolute" in r.stderr


def test_gateway_add_makes_a_private_settings_file(tmp_path):
    """A name wgt-ctl doesn't list: a tpk file to fill in, and a stop before any ssh."""
    store = tmp_path / "wg-tunnels"
    assert tpk(store, "new", "home").returncode == 0
    r = tpk(store, "home", "gateway", "add", "elsewhere")
    assert r.returncode == 0, r.stderr
    gw = store / "fleet" / "appliances" / "home" / "puck" / "gateways"
    assert mode(gw) == "0o700" and mode(gw / "elsewhere.conf") == "0o600"
    assert "fill in GATEWAY_SSH" in r.stderr


def test_a_hand_made_copy_is_made_private_when_read(tmp_path):
    store = tmp_path / "wg-tunnels"
    puck = store / "fleet" / "appliances" / "home" / "puck"
    puck.mkdir(parents=True)
    (puck / "puck.conf").write_text('SSH_LAN="pi@home.local"\n')
    os.chmod(puck / "puck.conf", 0o644)
    os.chmod(puck, 0o755)
    tpk(store, "home", "gateway")
    assert mode(puck) == "0o700" and mode(puck / "puck.conf") == "0o600"


def test_a_bad_jump_code_is_named_by_wgts_own_rule(tmp_path):
    """config checks a wgt gateway's jump codes with wgt (wgt_py); the message names the code."""
    store = tmp_path / "wg-tunnels"
    (store / "fleet" / "servers" / "gw").mkdir(parents=True)
    (store / "fleet" / "servers" / "gw" / "login").write_text("root@gw.example\n")
    assert tpk(store, "new", "home").returncode == 0
    (store / "fleet" / "appliances" / "home" / "puck" / "gateways").mkdir()
    (store / "fleet" / "appliances" / "home" / "puck" / "gateways" / "gw.conf").write_text(
        'TPK_ROUTING="wgt"\nWGT_SERVER="gw"\nJUMP_CODE="all"\n')
    r = tpk(store, "home", "config")
    assert r.returncode != 0 and "jump code 'all' won't do: 2-6 of" in r.stderr


def test_status_alert_sees_the_configs_in_use():
    """active_names reads status's rows (CONFIG, then LAST HANDSHAKE as ago prints it)."""
    from wgt.tpk.status import active_names
    rows = "".join(f"  {name:<28} {age:<14} 15M     167M\n" for name, age in (
        ("puck1.iphone", "41s ago"), ("puck1.mac", "2m ago"), ("puck1.tv", "3m ago"), ("puck1.steve", "never")))
    assert active_names("  CONFIG  LAST HANDSHAKE RX TX\n" + rows) == ["puck1.iphone", "puck1.mac"]


def conf(store, box):
    return store / "fleet" / "appliances" / box / "puck" / "puck.conf"


def wgt_gateway(store, box, server="gw"):
    (store / "fleet" / "servers" / server).mkdir(parents=True, exist_ok=True)
    (store / "fleet" / "servers" / server / "login").write_text(f"root@{server}.example\n")
    gws = store / "fleet" / "appliances" / box / "puck" / "gateways"
    gws.mkdir(exist_ok=True)
    (gws / f"{server}.conf").write_text(f'TPK_ROUTING="wgt"\nWGT_SERVER="{server}"\n')


def test_a_long_box_name_goes_by_a_short_one_on_its_links(tmp_path):
    """new takes a box name over 10 characters and, with no terminal to ask on, saves its
    first 10 as PUCK_NAME; the jump code comes from that, not from the box's name."""
    store = tmp_path / "wg-tunnels"
    r = tpk(store, "new", "fruitsalad-tm")
    assert r.returncode == 0, r.stderr
    assert 'PUCK_NAME="fruitsalad"' in conf(store, "fruitsalad-tm").read_text().splitlines()
    wgt_gateway(store, "fruitsalad-tm")
    r = tpk(store, "fruitsalad-tm", "config")
    assert r.returncode == 0, r.stderr
    assert re.search(r"JUMP_CODE\s+fruits$", r.stdout, re.M) and re.search(r"JUMP_LABEL\s+fruitsalad$", r.stdout, re.M)
    assert tpk(store, "new", "a" * 33).returncode != 0          # a box's own limit


def test_a_saved_puck_name_is_used_whatever_the_box_is_called(tmp_path):
    store = tmp_path / "wg-tunnels"
    assert tpk(store, "new", "fruitsalad-tm").returncode == 0
    c = conf(store, "fruitsalad-tm")
    c.write_text(c.read_text().replace('PUCK_NAME="fruitsalad"', 'PUCK_NAME="fruit"'))
    wgt_gateway(store, "fruitsalad-tm")
    r = tpk(store, "fruitsalad-tm", "config")
    assert r.returncode == 0, r.stderr
    assert re.search(r"JUMP_CODE\s+fruit$", r.stdout, re.M)


def test_a_long_box_name_with_no_puck_name_stops_without_a_terminal(tmp_path):
    store = tmp_path / "wg-tunnels"
    puck = conf(store, "fruitsalad-tm").parent
    puck.mkdir(parents=True)
    (puck / "puck.conf").write_text('SSH_LAN="root@10.20.30.1"\n')
    r = tpk(store, "fruitsalad-tm", "gateway")
    assert r.returncode != 0 and 'PUCK_NAME="fruitsalad"' in r.stderr
    assert "PUCK_NAME" not in (puck / "puck.conf").read_text()


def test_two_boxes_cant_go_by_the_same_puck_name(tmp_path):
    """A gateway tells its pucks apart by the name (wgpk_<name>)."""
    store = tmp_path / "wg-tunnels"
    assert tpk(store, "new", "fruit").returncode == 0
    r = tpk(store, "new", "fruitsalad-tm")                 # its default would be fruitsalad: fine
    assert r.returncode == 0, r.stderr
    c = conf(store, "fruitsalad-tm")
    c.write_text(c.read_text().replace('PUCK_NAME="fruitsalad"', 'PUCK_NAME="fruit"'))
    r = tpk(store, "fruitsalad-tm", "gateway")
    assert r.returncode != 0 and "puck 'fruit' goes by 'fruit'" in r.stderr
    r = tpk(store, "new", "fruit-and-more")                # fruit-and- is free; fruit-and-more2 would clash with it
    assert r.returncode == 0, r.stderr
    r = tpk(store, "new", "fruit-and-more2")
    assert r.returncode != 0 and "goes by 'fruit-and'" in r.stderr
    assert not conf(store, "fruit-and-more2").exists()       # asked before anything is made


def test_the_puck_name_is_asked_for_and_saved(tmp_path, monkeypatch):
    """With a terminal: the answer, or Enter for the first 10, is saved as PUCK_NAME."""
    from wgt.tpk import session as sess
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    c = conf(tmp_path / "wg-tunnels", "fruitsalad-tm")
    c.parent.mkdir(parents=True)
    for answer, want in (("", "fruitsalad"), ("fruit", "fruit")):
        c.write_text('SSH_LAN="root@10.20.30.1"\n')
        monkeypatch.setattr(sess, "have_tty", lambda: True)
        monkeypatch.setattr(sess, "tty_line", lambda prompt, a=answer: a)
        t = sess.Session(str(TPK.parent.parent), str(TPK.parent.parent / "appliances" / "tunnel-puck" / "scripts"))
        t.puck_name = "fruitsalad-tm"
        t.load_puck()
        assert t.var("PUCK_NAME") == want
        assert f'PUCK_NAME="{want}"' in c.read_text()


def test_a_puck_jumps_label_is_compared_whole():
    """tpk-ctl exit relabels a jump whose NAME isn't the settings' label: compared whole, so
    "Pat's home (puck)" (a longer label ending the same) still gets "home (puck)"."""
    from wgt.tpk.gateway_cmds import jump_name
    assert jump_name("fruit   Pat's home (puck)   up (1 active)   3   10.99.0.2:51822") == "Pat's home (puck)"
    assert jump_name("frui-p  fruit, puck's LAN (puck) (routes 192.168.101.0/24) idle   1   10.99.0.2:52014") \
        == "fruit, puck's LAN (puck)"
    assert jump_name("x  up and idle (puck)  partly up  0  1.2.3.4:5") == "up and idle (puck)"
