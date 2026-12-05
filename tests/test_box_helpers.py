"""The box scripts' small pure helpers, each pulled out of its script and run under the suite's
shell (the OpenWrt harness's: BusyBox sh, else dash): ids.sh's name checks and need_link,
puck-lib.sh's current_mode, exit_args and jump_vars, router.sh's val and vals. What they
answer is read by the rest of those scripts, so a drift here is a wrong name, port or file
on a box."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from openwrt.harness import REPO, SHELL, TPK

IDS = (TPK / "ids.sh").read_text()
PUCK_LIB = (TPK / "puck-lib.sh").read_text()
ROUTER = (REPO / "appliances" / "routers" / "openwrt" / "scripts" / "router.sh").read_text()


def func(text: str, name: str) -> str:
    """<name>'s definition in <text>: a one-line one, or from `name() {` to its `}`."""
    one = re.search(rf"^{name}\(\) \{{ .*\}}$", text, re.M)
    m = one or re.search(rf"^{name}\(\) \{{\n.*?^\}}$", text, re.M | re.S)
    assert m, name
    return m.group(0)


def sh(body: str, *defs: str, cwd: Path = None) -> subprocess.CompletedProcess:
    script = "set -eu\n" + "\n".join(defs) + "\n" + body
    return subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, cwd=cwd)


# --- ids.sh ---

NAMES = [func(IDS, n) for n in ("ids_die", "name_ok", "gateway_name_ok")]


@pytest.mark.parametrize("name", ["home", "a", "puck-1", "p2-x-3", "abcdefghijklmnop"])
def test_name_ok_takes_lowercase_digits_and_dashes_after_a_letter(name):
    r = sh(f"name_ok puck '{name}'; echo ok", *NAMES)
    assert (r.returncode, r.stdout) == (0, "ok\n"), r.stderr


@pytest.mark.parametrize("name, error", [
    ("Home", "a puck's name starts with a lowercase letter (got: Home)"),
    ("1home", "a puck's name starts with a lowercase letter (got: 1home)"),
    ("-home", "a puck's name starts with a lowercase letter (got: -home)"),
    ("", "a puck's name starts with a lowercase letter (got: nothing)"),
    ("hOme", "a puck's name is a-z, 0-9 and - (got: hOme)"),
    ("ho_me", "a puck's name is a-z, 0-9 and - (got: ho_me)"),
    ("ho.me", "a puck's name is a-z, 0-9 and - (got: ho.me)"),
    ("ho me", "a puck's name is a-z, 0-9 and - (got: ho me)"),
])
def test_name_ok_refuses_anything_else(name, error):
    r = sh(f"name_ok puck '{name}'; echo ok", *NAMES)
    assert r.returncode == 1 and r.stdout == "" and r.stderr == error + "\n"


@pytest.mark.parametrize("name", ["boba", "gw2", "abcdefghi"])
def test_gateway_name_ok_takes_up_to_nine_without_dashes(name):
    r = sh(f"gateway_name_ok '{name}'; echo ok", *NAMES)
    assert (r.returncode, r.stdout) == (0, "ok\n"), r.stderr


@pytest.mark.parametrize("name, error", [
    ("bo-ba", "a gateway's name is a-z and 0-9, no - (it names interfaces, and on OpenWrt uci sections: got bo-ba)"),
    ("abcdefghij", "a gateway's name is at most 9 characters, so wgpke_<name> fits an interface name "
                   "(got: abcdefghij)"),
    ("Boba", "a gateway's name starts with a lowercase letter (got: Boba)"),
    ("bo_ba", "a gateway's name is a-z, 0-9 and - (got: bo_ba)"),
])
def test_gateway_name_ok_refuses_the_rest(name, error):
    r = sh(f"gateway_name_ok '{name}'; echo ok", *NAMES)
    assert r.returncode == 1 and r.stdout == "" and r.stderr == error + "\n"


LINK = [*NAMES, func(IDS, "link_ids"), func(IDS, "need_link"), func(IDS, "map_ok")]


def test_need_link_stops_a_step_until_the_link_is_picked():
    r = sh("PUCK_NAME=home TPK_LINK= GATEWAY_NAME=boba; link_ids; need_link; echo ok", *LINK)
    assert r.returncode == 1 and r.stdout == "" and r.stderr == "TPK_LINK isn't set yet: tpk-ctl link picks it\n"
    r = sh("PUCK_NAME=home TPK_LINK=10.99.0.8/30 GATEWAY_NAME=boba; link_ids; need_link; echo ok", *LINK)
    assert (r.returncode, r.stdout) == (0, "ok\n"), r.stderr


# --- puck-lib.sh ---

PUCK = [func(PUCK_LIB, n) for n in ("die", "current_mode", "exit_args", "jump_vars")]
PUCK_VARS = "WG=. EXIT_SCRIPT=/usr/local/sbin/tunnel-puck-exit\n"


@pytest.mark.parametrize("conf, mode", [
    ("PostUp = /usr/local/sbin/tunnel-puck-exit up %i lan 10.100.2.0/24\n", "lan"),
    ("[Interface]\nPostUp = /usr/local/sbin/tunnel-puck-exit up %i egress+lan 10.100.2.0/24\n"
     "PostUp = /usr/local/sbin/tunnel-puck-exit up %i lan\n", "egress+lan"),       # the first
    ("PostUp = /usr/local/sbin/tunnel-puck-exit up %i egress\n", "egress"),
    ("PostUp = /usr/local/sbin/other up %i lan\n", "egress"),                      # not the exit's
    ("[Interface]\nAddress = 10.98.2.1/30\n", "egress"),                           # no exit line
    (None, "egress"),                                                               # no config
])
def test_current_mode_reads_the_exits_line_else_egress(tmp_path, conf, mode):
    if conf is not None:
        (tmp_path / "wgpke_boba.conf").write_text(conf)
    r = sh(PUCK_VARS + "current_mode wgpke_boba", *PUCK, cwd=tmp_path)
    assert (r.returncode, r.stdout) == (0, mode + "\n"), r.stderr


@pytest.mark.parametrize("mode, args", [("egress", "egress"), ("lan", "lan 10.100.2.0/24"),
                                        ("egress+lan", "egress+lan 10.100.2.0/24"),
                                        ("puck", "puck 192.168.101.0/24")])
def test_exit_args_adds_the_lan_map_where_the_lan_is_reached(mode, args):
    r = sh(f"LAN_MAP=10.100.2.0/24 PUCK_MAP=192.168.101.0/24; exit_args {mode}", *PUCK)
    assert (r.returncode, r.stdout) == (0, args + "\n"), r.stderr


SHOW_JUMP = 'echo "$JIF $JADDR $JPEER $JPORT $JFILE $JMODE"'


@pytest.mark.parametrize("which, got", [
    ("main", "wgpke_boba 10.98.2.1/30 10.98.2.2 51828 jump-for-gateway2.conf egress"),
    ("lan", "wgpka_boba 10.98.2.5/30 10.98.2.6 51829 jump-for-gateway2-lan.conf egress+lan"),
    ("lanonly", "wgpkl_boba 10.98.2.9/30 10.98.2.10 51830 jump-for-gateway2-lanonly.conf lan"),
    ("pucklan", "wgpkp_boba 10.98.2.13/30 10.98.2.14 52016 jump-for-gateway2-pucklan.conf puck"),
])
def test_jump_vars_names_each_reverse_tunnel_from_the_link(which, got):
    r = sh(f"PUCK_NAME=home TPK_LINK=10.99.0.8/30 GATEWAY_NAME=boba; link_ids; jump_vars {which}; {SHOW_JUMP}",
           *LINK, *PUCK)
    assert (r.returncode, r.stdout) == (0, got + "\n"), r.stderr


def test_jump_vars_needs_a_link_and_a_known_jump():
    r = sh(f"PUCK_NAME=home TPK_LINK=10.99.0.8/30 GATEWAY_NAME=boba; link_ids; jump_vars other; {SHOW_JUMP}",
           *LINK, *PUCK)
    assert r.returncode == 1 and r.stderr == "puck.sh: jump needs main, lan, lanonly or pucklan\n"
    r = sh(f"PUCK_NAME=home TPK_LINK= GATEWAY_NAME=boba; link_ids; jump_vars main; {SHOW_JUMP}", *LINK, *PUCK)
    assert r.returncode == 1 and r.stdout == "" and "TPK_LINK isn't set yet" in r.stderr


@pytest.mark.parametrize("n, given, got", [
    (2, "", "10.101.2.0/24"), (63, "", "10.101.63.0/24"), (2, "192.168.101.0/24", "192.168.101.0/24"),
    (2, "172.31.9.0/24", "172.31.9.0/24"), (2, "10.101.7.0/24", "10.101.7.0/24")])
def test_the_puck_lan_map_is_the_links_or_the_one_you_pick(n, given, got):
    r = sh(f'PUCK_NAME=home TPK_LINK=10.99.0.{4 * n}/30 GATEWAY_NAME=boba JUMP_PUCKLAN_MAP="{given}"; '
           'link_ids; echo "$PUCK_MAP $RTUN_PL_PORT"', *LINK)
    assert (r.returncode, r.stdout) == (0, f"{got} {52014 + n}\n"), r.stderr


@pytest.mark.parametrize("given", ["192.168.101.5/24", "192.168.1.0/25", "8.8.8.0/24", "10.100.3.0/24",
                                   "10.98.0.0/24", "10.99.0.0/24", "10.9.8.0/24", "172.32.0.0/24",
                                   "192.169.1.0/24", "10..1.0/24", "10.300.1.0/24", "a.b.c.0/24", "10.1.0/24"])
def test_a_puck_lan_map_that_isnt_a_private_24_clear_of_the_tools_ranges_is_refused(given):
    r = sh(f'PUCK_NAME=home TPK_LINK=10.99.0.8/30 GATEWAY_NAME=boba JUMP_PUCKLAN_MAP="{given}"; link_ids', *LINK)
    assert r.returncode == 1 and "JUMP_PUCKLAN_MAP must be a private /24" in r.stderr


# --- router.sh ---

VALS = [func(ROUTER, "val"), func(ROUTER, "vals")]
CONF = ("[Interface]\r\nPrivateKey = first-key=  \r\nAddress=10.77.1.2/32 , fd00::2/128,\r\n"
        "Address = 10.77.1.3/32\r\nAddressing = no\r\nDNS = 1.1.1.1\t\r\n\r\n[Peer]\r\n"
        "PrivateKey = second-key=\r\nAllowedIPs = 0.0.0.0/0,::/0\r\n")


@pytest.mark.parametrize("key, value", [("PrivateKey", "first-key="), ("Address", "10.77.1.2/32 , fd00::2/128,"),
                                        ("DNS", "1.1.1.1"), ("Endpoint", "")])
def test_val_is_a_keys_first_value_trimmed_crlf_or_not(tmp_path, key, value):
    (tmp_path / "t.conf").write_text(CONF)
    r = sh(f"val t.conf {key}; echo end", *VALS, cwd=tmp_path)
    assert (r.returncode, r.stdout) == (0, (value + "\n" if value else "") + "end\n"), r.stderr


@pytest.mark.parametrize("key, items", [("Address", ["10.77.1.2/32", "fd00::2/128", "10.77.1.3/32"]),
                                        ("AllowedIPs", ["0.0.0.0/0", "::/0"])])
def test_vals_is_every_item_of_every_line_of_a_key(tmp_path, key, items):
    (tmp_path / "t.conf").write_text(CONF)
    r = sh(f"vals t.conf {key}", *VALS, cwd=tmp_path)
    assert (r.returncode, r.stdout.splitlines()) == (0, items), r.stderr


def test_vals_of_a_missing_key_says_nothing_and_fails(tmp_path):
    """conf_problem reads `vals ... | grep -q .`: no Address is "no Address"."""
    (tmp_path / "t.conf").write_text(CONF)
    r = sh("vals t.conf Endpoint || echo none", *VALS, cwd=tmp_path)
    assert r.stdout == "none\n"
