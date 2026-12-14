"""bin/wrt-ctl does what it did: each scenario's exit code, output, calls and changed
files match its golden (tests/golden/wrt/<name>.txt). TPK_RECORD=1 rewrites them, for
a deliberate change: read the diff. Same harness as tpk-ctl's (tests/tpk/)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tpk.harness import fresh

GOLDEN = Path(__file__).resolve().parent / "golden" / "wrt"
YES = {"WRT_YES": "1"}


def _reply(kind, key, out, rc=0):
    def setup(b):
        b.replies[kind][key] = [out, rc]
    return setup


def _wifi(text):
    def setup(b):
        (b.store / "fleet" / "appliances" / "r1" / "wifi.conf").write_text(text)
    return setup


def _ap(text):
    def setup(b):
        (b.store / "fleet" / "appliances" / "r1" / "ap.conf").write_text(text)
    return setup


def _no_configs(b):
    """A router whose device has no configs yet, and none on the router."""
    import shutil
    shutil.rmtree(b.store / "devices" / "r1" / "config")


def _ssh_at(addr):
    def setup(b):
        (b.store / "fleet" / "appliances" / "r1" / "router" / "router.conf").write_text(
            f'SSH="root@{addr}"           # how ssh reaches it\n')
    return setup


def _router_conf(extra):
    def setup(b):
        f = b.store / "fleet" / "appliances" / "r1" / "router" / "router.conf"
        f.write_text(f.read_text() + extra)
    return setup


def _pucknet(rc):
    """r1 has pucknet slot 4; its SSH answers (rc 0) or not (255)."""
    def setup(b):
        (b.store / "fleet" / "pucknet.json").write_text(
            '{"secret": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "psk": 1, "slots": {"r1": {"slot": 4}}}\n')
        b.replies["probe"]["root@r1.lan"] = rc
    return setup


def _both(*fns):
    def setup(b):
        for f in fns:
            f(b)
    return setup


def _has_tunnels(b):
    """The router has wrt's tunnels (router.sh names lists them)."""
    b.replies["script"]["router.sh names"] = ["wg_dengar_wpchi - wrt: dengar.warp.chi-us.r1 on dengar\n", 0]


def _emptied(b):
    """The device's folder is there, with no configs in it."""
    for f in (b.store / "devices" / "r1" / "config").iterdir():
        f.unlink()


def _unreadable(b):
    """The device's config folder is there but can't be listed."""
    (b.store / "devices" / "r1" / "config").chmod(0)


def _bad_config(b):
    """One of the device's configs has no Endpoint."""
    f = b.store / "devices" / "r1" / "config" / "dengar.r1.conf"
    f.write_text("".join(line for line in f.read_text().splitlines(True) if not line.startswith("Endpoint")))


def _only_one(b):
    """One config left: dengar.r1."""
    for f in (b.store / "devices" / "r1" / "config").iterdir():
        if f.name != "dengar.r1.conf":
            f.unlink()


STATUS = ("TUNNEL wg_dengar 'up' 30 active wrt: dengar.r1 on dengar\nACTIVE=wg_dengar\nKILLSWITCH=on\n"
          "HTTPS=off\nUPLINK=wwan\n")

# name: (args, env, stdin, setup)
SCENARIOS = {
    "help": ([], {}, "", None),
    "new": (["new", "r2", "10.0.0.1"], {}, "", None),
    "new-wifi": (["new", "r2", "10.0.0.1", "--wifi"], {}, "", None),
    "new-dry": (["new", "r2", "10.0.0.1", "--wifi"], {"WRT_DRY_RUN": "1"}, "", None),
    "new-exists": (["new", "r1"], {}, "", None),
    "new-bad-name": (["new", "R2"], {}, "", None),
    "new-no-name": (["new"], {}, "", None),
    "new-command-word": (["new", "status"], {}, "", None),
    "config": (["r1", "config"], {}, "", None),
    "config-only-router": (["config"], {}, "", None),
    "no-such-router": (["r9", "config"], {}, "", None),
    "check": (["r1", "check"], {}, "", _reply("script", "router.sh check", "PASS  OpenWrt 25.12\n")),
    "check-via-pucknet": (["r1", "check"], {}, "", _pucknet(255)),
    "check-ssh-first": (["r1", "check"], {}, "", _pucknet(0)),
    "check-clash": (["r1", "check"], {}, "", _reply("script", "router.sh check", "CLASH x\n", 1)),
    "init": (["r1", "init"], {}, "", None),
    "init-wifi": (["r1", "init"], {}, "", _wifi("Bespin::correct-horse\n")),
    "sync": (["r1", "sync"], {}, "", None),
    "sync-no-configs": (["r1", "sync"], {}, "", _no_configs),
    # H8: no configs while the router has tunnels: never by accident (WRT_YES isn't enough).
    "sync-empty-has-tunnels": (["r1", "sync"], YES, "", _both(_emptied, _has_tunnels)),
    "sync-empty-allowed": (["r1", "sync", "--allow-empty"], YES, "", _both(_emptied, _has_tunnels)),
    "sync-missing-has-tunnels": (["r1", "sync", "--allow-empty"], YES, "", _both(_no_configs, _has_tunnels)),
    "sync-unreadable": (["r1", "sync"], YES, "", _unreadable),
    # M12: a config that can't be a tunnel stops the sync before anything is sent.
    "sync-bad-config": (["r1", "sync"], YES, "", _bad_config),
    "remove-last": (["r1", "remove", "dengar", "r1"], YES, "", _both(_only_one, _has_tunnels)),
    "remove-last-allowed": (["r1", "remove", "dengar", "r1", "--allow-empty"], YES, "", _both(_only_one, _has_tunnels)),
    "use": (["r1", "use", "wg_dengar"], {}, "", None),
    "use-none-given": (["r1", "use"], {}, "", None),
    "killswitch": (["r1", "killswitch"], {}, "", _reply("script", "router.sh killswitch", "KILLSWITCH=on\n")),
    "killswitch-on": (["r1", "killswitch", "on"], {}, "", None),
    "status": (["r1", "status"], {}, "", _reply("script", "router.sh status", STATUS)),
    "status-bad": (["r1", "status", "--now"], {}, "", None),
    "status-watch-bad": (["r1", "status", "--watch", "0"], {}, "", None),
    "add": (["r1", "add", "dengar", "--exit", "chi-us"], YES, "", None),
    "add-no-server": (["r1", "add"], YES, "", None),
    "remove": (["r1", "remove", "dengar", "warp.chi-us.r1"], YES, "", None),
    "remove-bad": (["r1", "remove", "dengar"], YES, "", None),
    "wifi-sync": (["r1", "wifi", "sync"], YES, "", _wifi("# mine\nBespin::correct-horse\nCafe::\n")),
    "wifi-sync-bad": (["r1", "wifi", "sync"], YES, "", _wifi("Bespin::short\n")),
    "wifi-sync-missing": (["r1", "wifi", "sync"], YES, "", None),
    "wifi-list": (["r1", "wifi"], {}, "", None),
    "wifi-add": (["r1", "wifi", "add", "Bespin"], YES, "correct-horse\n", None),
    "wifi-add-eof": (["r1", "wifi", "add", "Bespin"], YES, "", None),
    "wifi-add-open": (["r1", "wifi", "add", "Cafe", "--open"], YES, "", None),
    "ap-sync": (["r1", "ap", "sync"], {}, "", _ap("home-ap::correct-horse\nap_radios=radio1\n")),
    "ap-sync-bad-radios": (["r1", "ap", "sync"], {}, "", _ap("ap_radios=one two\n")),
    "ap-sync-missing": (["r1", "ap", "sync"], {}, "", None),
    "ap-use": (["r1", "ap", "use", "home-ap"], {}, "", None),
    "https": (["r1", "https"], {}, "", None),
    "https-off": (["r1", "https", "off"], {}, "", None),
    "https-on": (["r1", "https", "on"], {}, "", None),
    "https-bad": (["r1", "https", "on", "now"], {}, "", None),
    # The box's port (applwifi.cmd_port, tpk-ctl's too): shown, moved (one port: asked first), refused.
    "port": (["r1", "port"], {}, "", _reply("script", "router.sh port", "PORT=lan\nPRIORITY=low\n")),
    "port-uplink-high": (["r1", "port"], {}, "", _reply("script", "router.sh port", "PORT=wan\nPRIORITY=high\n")),
    "port-priority": (["r1", "port", "priority"], {}, "", _reply("script", "router.sh port", "PRIORITY=low\n")),
    "port-priority-high": (["r1", "port", "priority", "high"], {}, "", None),
    "port-priority-bad": (["r1", "port", "priority", "middle"], {}, "", None),
    "port-two": (["r1", "port"], {}, "", _reply("script", "router.sh port", "PORT=wanport\nWANPORT=eth1\n")),
    "port-wan": (["r1", "port", "wan"], YES, "", _reply("script", "router.sh port", "PORT=lan\n")),
    "port-wan-no-tty": (["r1", "port", "wan"], {}, "", _reply("script", "router.sh port", "PORT=lan\n")),
    "port-bad": (["r1", "port", "up"], {}, "", None),
    # The box's LAN address (applwifi.cmd_lan, tpk-ctl's too): shown, set (asked first; router.conf's
    # SSH follows an address, never a hostname), refused (not an address/bits, the tools' ranges).
    "lan": (["r1", "lan"], {}, "", _reply("script", "router.sh box-lan", "LAN=10.10.10.10/24\n")),
    "lan-set": (["r1", "lan", "192.168.100.1/24"], YES, "", _both(
        _ssh_at("10.10.10.10"), _reply("script", "router.sh box-lan", "LAN=192.168.100.1/24\nWAS=10.10.10.10/24\n"))),
    "lan-set-hostname": (["r1", "lan", "192.168.100.1/24"], YES, "", _reply(
        "script", "router.sh box-lan", "LAN=192.168.100.1/24\nWAS=10.10.10.10/24\n")),
    "lan-no-tty": (["r1", "lan", "192.168.100.1/24"], {}, "", None),
    "lan-bad": (["r1", "lan", "192.168.100.1"], {}, "", None),
    "lan-tools-range": (["r1", "lan", "10.101.3.1/24"], YES, "", None),
    "lan-pucknet-range": (["r1", "lan", "10.102.3.1/24"], YES, "", None),
    # The box's own settings (router.conf; defaults when left out), sent with every step, set by settings and init.
    "settings": (["r1", "settings"], {}, "", None),
    "settings-set": (["r1", "settings"], {}, "", _router_conf('HTTPS="on"\nWG_WATCHDOG="off"\nLOG_KB="off"\n')),
    "settings-bad": (["r1", "settings"], {}, "", _router_conf('WG_WATCHDOG="90"\n')),
    "settings-bad-log": (["r1", "settings"], {}, "", _router_conf('LOG_KB="8"\n')),
    "settings-extra": (["r1", "settings", "now"], {}, "", None),
    "log": (["r1", "log"], {}, "", _reply("script", "router.sh log-show", "Dec 12 05:08 boot\nDec 12 05:16 up\n")),
    "log-bad": (["r1", "log", "show"], {}, "", None),
    "wifi-off": (["r1", "wifi", "off", "Cafe"], YES, "", _wifi("Bespin::correct-horse\nCafe::\n")),
    "wifi-off-missing": (["r1", "wifi", "off", "Dagobah"], YES, "", _wifi("Bespin::correct-horse\n")),
    "undo-no-tty": (["r1", "undo"], {}, "", None),
    "undo": (["r1", "undo"], YES, "", None),
    "unknown": (["r1", "bogus"], {}, "", None),
}


def header(name, args, env, stdin):
    shown_env = " ".join(f"{k}={v}" for k, v in sorted(env.items()))
    return f"# {name}\n$ {shown_env + ' ' if shown_env else ''}wrt-ctl {' '.join(args)}\n" + (
        f"< {stdin!r}\n" if stdin else "")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scenario(name, tmp_path):
    args, env, stdin, setup = SCENARIOS[name]
    bench = fresh(tmp_path / "bench")
    if setup:
        setup(bench)
    got = header(name, args, env, stdin) + bench.run(args, env, stdin, prog="wrt-ctl")
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("TPK_RECORD"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        path.write_text(got)
        return
    assert got == path.read_text()


def test_tunnel_names():
    """As fruitsalad's were named by hand, 15 characters at most, distinct."""
    from wgt.wrt import tunnel_names
    files = ["dengar.warp.chi-us.r.conf", "dengar.warp.r.conf", "ig88.warp.r.conf",
             "proton.chicago-US-IL-802.r.conf", "proton.chicago-US-IL-902.r.conf", "warp.r.conf",
             "averyverylongservername.x.r.conf", "averyverylongservername.y.r.conf"]
    names = {f: n for n, f in tunnel_names(files, "r")}
    assert names["dengar.warp.chi-us.r.conf"] == "wg_dengar_wpchi"
    assert names["dengar.warp.r.conf"] == "wg_dengar_wp"
    assert names["proton.chicago-US-IL-802.r.conf"] == "wg_proton_ch802"
    assert names["warp.r.conf"] == "wg_warp"
    assert all(len(n) <= 15 for n in names.values())
    assert len(set(names.values())) == len(names)


def test_tunnel_names_kept(tmp_path):
    """A config the router already has keeps its tunnel's name: a new config that sorts
    first and shortens to the same name takes another, never the one in use."""
    from wgt.wrt import tunnel_names
    old = tmp_path / "proton.chicago-US-IL-902.r.conf"
    new = tmp_path / "proton.chicago-US-IL-802.r.conf"
    old.write_text("[Interface]\n")
    new.write_text("[Interface]\n")
    first = dict(tunnel_names([str(old)], "r"))
    assert list(first) == ["wg_proton_ch902"]
    both = {f: n for n, f in tunnel_names([str(old), str(new)], "r", {"proton.chicago-US-IL-902.r": "wg_proton_ch902"})}
    assert both[str(old)] == "wg_proton_ch902"
    assert both[str(new)] != "wg_proton_ch902"
    same = tmp_path / "proton.chi-US-IL-902.r.conf"          # shortens to ch902 too, and sorts first
    same.write_text("# wireguard-tools client: other on proton\n")
    have = {"proton.chicago-US-IL-902.r": "wg_proton_ch902"}
    kept = {f: n for n, f in tunnel_names([str(old), str(same)], "r", have)}
    assert kept[str(old)] == "wg_proton_ch902"
    assert kept[str(same)] not in ("wg_proton_ch902", "") and len(kept[str(same)]) <= 15


def test_a_renamed_config_keeps_its_tunnel_by_key_over_a_new_one_with_its_old_name(tmp_path):
    """Keys first, then descriptions: a new config whose header is the renamed one's old,
    sorting first, took the tunnel (the one in use, rebuilt from another key)."""
    from wgt.wrt import tunnel_names
    from wgt.wrt.core import fingerprint
    key = "PrivateKey = " + "A" * 43 + "=\n"
    renamed = tmp_path / "dengar.z.r1.conf"
    renamed.write_text("# wireguard-tools client: z.r1 on dengar\n[Interface]\n" + key)
    new = tmp_path / "dengar.a.r1.conf"
    new.write_text("# wireguard-tools client: old.r1 on dengar\n[Interface]\nPrivateKey = " + "B" * 43 + "=\n")
    have = {f"fp:{fingerprint(str(renamed))}": "wg_dengar_old", "old.r1 on dengar": "wg_dengar_old"}
    got = {f: n for n, f in tunnel_names([str(new), str(renamed)], "r1", have)}
    assert got[str(renamed)] == "wg_dengar_old" and got[str(new)] != "wg_dengar_old"


def test_a_setting_router_sh_cant_read_is_refused_before_its_sent():
    """config_problem reads settings as router.sh does (a key at the line's start): an
    indented PrivateKey passed here, and router.sh stopped the sync part-way."""
    from wgt.wrt.core import config_problem
    good = ("[Interface]\nPrivateKey = " + "A" * 43 + "=\nAddress = 10.9.4.2/32\n[Peer]\nPublicKey = "
            + "C" * 42 + "A=\nAllowedIPs = 0.0.0.0/0\nEndpoint = h:51820\n")
    assert config_problem(good) == ""
    assert "PrivateKey" in config_problem(good.replace("PrivateKey =", "  PrivateKey ="))


def test_status_says_a_kill_switch_held_off():
    """Set on, but no tunnels: it's held off, and status says why (not a bare "off")."""
    from wgt.wrt import status_text
    got = status_text("ACTIVE=none\nKILLSWITCH=off\nKILLSWITCH_SET=on\nUPLINK=wan\n")
    assert "kill switch: off (set on: held off while there are no tunnels)" in got
    assert "kill switch: on " in status_text("ACTIVE=none\nKILLSWITCH=on\nKILLSWITCH_SET=on\n")
    assert "kill switch: off " in status_text("ACTIVE=none\nKILLSWITCH=off\nKILLSWITCH_SET=off\n")


def test_status_says_why_there_is_no_internet():
    """Kill switch on and every tunnel stopped: the LAN has no internet, and status says why."""
    from wgt.wrt import status_text
    got = status_text("TUNNEL wg_a down - - wrt: a\nACTIVE=none\nKILLSWITCH=on\n")
    assert "kill switch: on, and no tunnel up: the LAN has no internet" in got
    assert "kill switch: on " in status_text("TUNNEL wg_a up 5 active wrt: a\nACTIVE=wg_a\nKILLSWITCH=on\n")


def test_a_renamed_config_keeps_its_tunnel_by_its_key(tmp_path):
    """M13: the router knows a tunnel by its key's fingerprint first: a config renamed on the
    server (a new header, a new file name) is the same tunnel, its name and its being in use kept."""
    from wgt.wrt import fingerprint, tunnel_names
    key = "cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA="
    old = tmp_path / "dengar.warp.r1.conf"
    old.write_text(f"# wireguard-tools client: warp.r1 on dengar\n[Interface]\nPrivateKey = {key}\n")
    new = tmp_path / "dengar.warp.home.r1.conf"
    new.write_text(f"# wireguard-tools client: warp.home.r1 on dengar\n[Interface]\nPrivateKey = {key}\n")
    have = {"warp.r1 on dengar": "wg_dengar_wp", f"fp:{fingerprint(str(old))}": "wg_dengar_wp"}
    assert tunnel_names([str(new)], "r1", have) == [("wg_dengar_wp", str(new))]
    assert len(fingerprint(str(new))) == 16 and key not in fingerprint(str(new))


def test_status_says_which_tunnel_is_up_and_the_web_pages_https():
    from wgt.wrt import status_text
    lines = ("TUNNEL wg_a up 59 active wrt: a\nPATH wg_a LAN -> ig88 -> WARP\nTUNNEL wg_b down - - wrt: b\n"
             "ACTIVE=wg_a\nKILLSWITCH=on\n")
    got = status_text(lines + "HTTPS=both\n")
    assert "tunnel up: wg_a (LAN → ig88 → WARP, handshake 59s ago)" in got
    assert "web page: HTTP and HTTPS, not forced" in got
    assert "tunnel up: none" in status_text("TUNNEL wg_b down - - wrt: b\nACTIVE=none\n")
    assert "web page: plain HTTP only" in status_text("HTTPS=off\n")
    assert "web page: HTTPS (plain HTTP is sent there)" in status_text("HTTPS=on\n")
    assert "the router's wrt helper is older" in status_text(lines)      # a helper from before HTTPS=


def test_status_says_travelmates_wifi_uplink():
    """The Wi-Fi uplink line, as LuCI's page says it (wifiUplink); none from an older helper."""
    from wgt.wrt import status_text
    base = "ACTIVE=none\nKILLSWITCH=off\nUPLINK=phy0-sta0\n"
    assert "Wi-Fi uplink: Hotel (connected, net ok/58)" in status_text(
        base + "TRM_SSID=Hotel\nTRM_STATE=connected, net ok/58\n")
    assert "Wi-Fi uplink: running, not connected" in status_text(base + "TRM_SSID=\nTRM_STATE=running, not connected\n")
    assert "Wi-Fi uplink: no status from Travelmate" in status_text(base + "TRM_SSID=\nTRM_STATE=\n")
    assert "Wi-Fi uplink" not in status_text(base)


def test_lan_set_follows_router_conf(tmp_path):
    """lan-set's router.conf: SSH names the new address, its comment kept."""
    args, env, stdin, setup = SCENARIOS["lan-set"]
    bench = fresh(tmp_path / "bench")
    setup(bench)
    bench.run(args, env, stdin, prog="wrt-ctl")
    conf = (bench.store / "fleet" / "appliances" / "r1" / "router" / "router.conf").read_text()
    assert conf == 'SSH="root@192.168.100.1"           # how ssh reaches it\n'


def test_lan_address_keeps_clear_of_puck_maps(tmp_path, monkeypatch):
    """A puck's own-LAN map (JUMP_PUCKLAN_MAP) is what devices reach through a tunnel: no box's
    LAN may be it. Also refused: public, too small or large, the network's own address."""
    from wgt.ctl import applwifi
    from wgt.ctl.applctl import Stop
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path))
    gws = tmp_path / "fleet" / "appliances" / "fruit" / "puck" / "gateways"
    gws.mkdir(parents=True)
    (tmp_path / "fleet" / "appliances" / "fruit" / "puck" / "puck.conf").write_text("")
    (gws / "dengar.conf").write_text('JUMP_PUCKLAN_MAP="192.168.101.0/24"\n')
    assert str(applwifi.lan_address("192.168.100.1/24")) == "192.168.100.1/24"
    for bad in ("192.168.101.1/24", "192.168.100.1/16", "8.8.8.1/24", "192.168.100.0/24",
                "192.168.100.1/31", "10.9.8.1/24", "192.168.100.1", "fd00::1/64"):
        with pytest.raises(Stop):
            applwifi.lan_address(bad)


def test_lan_set_carries_the_host_key(tmp_path, monkeypatch):
    """The box's key, known at its old address (plain or hashed), is known at the new one too;
    a different key already there is left, with a warning; nothing for the old: nothing done."""
    import base64
    import hashlib
    import hmac

    from wgt.ctl import applwifi
    monkeypatch.setenv("HOME", str(tmp_path))
    kh = tmp_path / ".ssh" / "known_hosts"
    kh.parent.mkdir()
    salt = b"0123456789abcdefghij"
    hashed = "|1|" + base64.b64encode(salt).decode() + "|" + base64.b64encode(
        hmac.new(salt, b"10.10.10.10", hashlib.sha1).digest()).decode()
    kh.write_text(f"{hashed} ssh-ed25519 AAAAgl\nother.host ssh-rsa AAAAx\n")
    applwifi.follow_host_key("10.10.10.10", "192.168.100.1")
    assert kh.read_text().endswith("192.168.100.1 ssh-ed25519 AAAAgl\n")
    before = kh.read_text()
    applwifi.follow_host_key("10.10.10.10", "192.168.100.1")          # again: already there
    applwifi.follow_host_key("10.1.1.1", "192.168.100.9")              # old unknown
    assert kh.read_text() == before
    kh.write_text("10.10.10.10 ssh-ed25519 AAAAgl\n192.168.102.1 ssh-ed25519 AAAAold\n")
    applwifi.follow_host_key("10.10.10.10", "192.168.102.1")
    assert "192.168.102.1 ssh-ed25519 AAAAgl" not in kh.read_text()


def test_status_says_a_split_tunnel_and_the_kill_switch_it_holds_off():
    from wgt.wrt.status import status_text
    got = status_text("TUNNEL wg_a up 5 active wrt: a\nPATH wg_a LAN -> dengar -> fruit LAN (frui-p)\n"
                      "SPLIT wg_a 192.168.101.0/24, 10.9.8.0/24\n"
                      "ACTIVE=wg_a\nKILLSWITCH=off\nKILLSWITCH_SET=on\nKILLSWITCH_HELD=split\nUPLINK=wan\n")
    assert "LAN → dengar → fruit LAN (frui-p) (split: 192.168.101.0/24, 10.9.8.0/24)" in got
    assert "kill switch: not used (a split tunnel is in use; using a full one turns it on)" in got
