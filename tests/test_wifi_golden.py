"""What openwrt-lib.sh's Wi-Fi and access-point steps leave on an OpenWrt box, pinned (review
1795999646 M2): after each scenario, the committed wireless, travelmate and network packages
(sections in order), the service calls of the last step and the box's notes (/etc/owrt),
under tests/golden/wifi/<case>.txt. Recorded from the steps as they decide everything on the
box: the baseline a plan made by the appliance tools must leave the same. The restart each
step leaves running detached (`wifi reload`, Travelmate's restart) is left out of the calls:
when it lands in the log is the scheduler's. UPDATE_GOLDEN=1 rewrites them: read the diff."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import GOLDEN, assert_golden
from openwrt.harness import Box
from test_openwrt_shell import IW_CLIENT, fresh_router, wifi_box
from test_router_golden import shown

DETACHED = ("wifi reload", "wifi up", "init.d/travelmate restart")
SERVICE = ("init.d/travelmate", "init.d/network", "wifi ")


def notes(b: Box) -> str:
    d = b.root / "etc" / "owrt"
    out = []
    for p in sorted(d.rglob("*")) if d.exists() else []:
        if p.is_file():
            out.append(f"{oct(p.stat().st_mode & 0o777)} {p.relative_to(b.root)}")
            out += ["    " + x for x in p.read_text().splitlines()]
    return "".join(x + "\n" for x in out)


def record(b: Box) -> str:
    calls = [c for c in b.calls() if c.startswith(SERVICE) and not c.startswith(DETACHED)]
    text = "".join(f"--- {p}\n{shown(b, p)}" for p in ("wireless", "travelmate", "network"))
    text += "--- service calls (the last step, but its detached restart)\n" + "".join(c + "\n" for c in calls)
    return (text + f"--- notes\n{notes(b)}").replace(str(b.root), "<box>")


def step(b: Box, name: str, ok: bool = True, **settings: str) -> None:
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router(name, **settings)
    assert (rc == 0) == ok, err


TWO = "Bespin::correct-horse\nCafe::"


def own_router(b: Box) -> None:
    """The router's own station for Bespin and its Travelmate entries for Bespin and MedallionNet."""
    b.uci("set network.wwan=interface", "set wireless.trm_uplink4=wifi-iface", "set wireless.trm_uplink4.device=radio0",
          "set wireless.trm_uplink4.mode=sta", "set wireless.trm_uplink4.ssid=Bespin",
          "set wireless.trm_uplink4.network=wwan", "set wireless.trm_uplink4.disabled=0",
          "add travelmate uplink", "set travelmate.@uplink[0].device=radio0", "set travelmate.@uplink[0].ssid=Bespin",
          "set travelmate.@uplink[0].enabled=1",
          "add travelmate uplink", "set travelmate.@uplink[1].device=radio0",
          "set travelmate.@uplink[1].ssid=MedallionNet", "set travelmate.@uplink[1].enabled=1")


def own_ap(b: Box) -> None:
    b.uci("set wireless.default_radio0=wifi-iface", "set wireless.default_radio0.device=radio1",
          "set wireless.default_radio0.mode=ap", "set wireless.default_radio0.ssid=OpenWrt",
          "set wireless.default_radio0.disabled=1")


def on_ethernet(b: Box) -> None:
    b.state(iwinfo="", route="default via 192.168.1.1 dev eth1\n")


def older_tool(b: Box) -> None:
    """An older tunnel-puck's names: its uplink network, station and entry."""
    b.uci("set network.tpk_wwan=interface", "set network.tpk_wwan.proto=dhcp",
          "set wireless.tpk_sta_1_radio0=wifi-iface", "set wireless.tpk_sta_1_radio0.device=radio0",
          "set wireless.tpk_sta_1_radio0.mode=sta", "set wireless.tpk_sta_1_radio0.ssid=Bespin",
          "set wireless.tpk_sta_1_radio0.network=tpk_wwan",
          "set travelmate.tpk_up_1_radio0=uplink", "set travelmate.tpk_up_1_radio0.device=radio0",
          "set travelmate.tpk_up_1_radio0.ssid=Bespin", "set travelmate.global.trm_iface=tpk_wwan")


# (box: connected to, setup), then the steps: (step, ok, settings)
SCENARIOS = {
    "wifi-sync": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO})]),
    "wifi-sync-captive-off": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO, "WIFI_CAPTIVE": "0"})]),
    "wifi-sync-again": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": TWO})] * 2),
    "wifi-sync-renumbered": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                        ("wifi-sync", True, {"WIFI_LIST": "Cafe::\nBespin::correct-horse"})]),
    "wifi-sync-keeps-the-uplink": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                                    ("wifi-sync", True, {"WIFI_LIST": "Cafe::"})]),
    "wifi-sync-routers-own": ("Bespin", own_router, [("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse"})]),
    "wifi-sync-older-tool": ("", older_tool, [("wifi-sync", True, {"WIFI_LIST": TWO})]),
    "wifi-sync-one-off": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse\n!Cafe::"})]),
    "wifi-sync-routers-own-off": ("", own_router,
                                  [("wifi-sync", True, {"WIFI_LIST": "Cafe::\n!Bespin::correct-horse"})]),
    "wifi-sync-empty-refused": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                           ("wifi-sync", False, {"WIFI_LIST": ""})]),
    "wifi-add": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                            ("wifi-add", True, {"WIFI_SSID": "Dagobah", "WIFI_PSK": "swamp"})]),
    "wifi-add-again": ("", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                  ("wifi-add", True, {"WIFI_SSID": "Cafe", "WIFI_PSK": "now-locked"})]),
    "wifi-remove-one": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                         ("wifi-remove", True, {"WIFI_SSID": "Cafe"})]),
    "wifi-remove-uplink-refused": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": TWO}),
                                                    ("wifi-remove", False, {"WIFI_SSID": "Bespin"})]),
    "wifi-remove-all-routers-own": ("Bespin", own_router, [("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse"}),
                                                           (on_ethernet, True, {}),
                                                           ("wifi-remove", True, {"WIFI_SSID": "all"})]),
    "ap-sync": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse"}),
                                 ("ap-sync", True, {"AP_LIST": "home::12345678\nguest::@5g"})]),
    "ap-sync-then-wifi-sync": ("Bespin", None, [("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse"}),
                                                ("ap-sync", True, {"AP_LIST": "home::12345678"}),
                                                ("wifi-sync", True, {"WIFI_LIST": "Bespin::correct-horse"})]),
    "ap-sync-again": ("Bespin", None, [("ap-sync", True, {"AP_LIST": "home::12345678\nguest::@5g"})] * 2),
    "ap-sync-routers-own": ("", own_ap, [("ap-sync", True, {"AP_LIST": "home::12345678\nOpenWrt::"})]),
    "ap-sync-routers-own-back": ("", own_ap, [("ap-sync", True, {"AP_LIST": "home::12345678\nOpenWrt::"}),
                                              ("ap-sync", True, {"AP_LIST": ""})]),
    "ap-sync-radios-named": ("Bespin", None, [("ap-sync", True, {"AP_LIST": "home::12345678\nap_radios=0"})]),
    "ap-use": ("Bespin", None, [("ap-sync", True, {"AP_LIST": "home::12345678\nguest::@5g"}),
                                ("ap-use", True, {"AP_SSID": "guest"})]),
}


def one_radio(tmp_path: Path) -> Box:
    b = fresh_router(tmp_path)
    b.uci("set wireless.radio0=wifi-device", "set wireless.radio0.band=2g", "set travelmate.global=travelmate")
    b.state(iwinfo=IW_CLIENT.format(ssid="Bespin"))
    return b


def run(case: str, tmp_path: Path) -> Box:
    connected, setup, steps = SCENARIOS[case]
    b = wifi_box(tmp_path, connected_to=connected)
    (b.root / "etc/init.d/travelmate").chmod(0o755)
    if setup:
        setup(b)
    for name, ok, settings in steps:
        if callable(name):
            name(b)
            continue
        step(b, name, ok, **settings)
    return b


@pytest.mark.parametrize("case", sorted(SCENARIOS))
def test_wifi_leaves_what_the_golden_says(case, tmp_path):
    b = run(case, tmp_path)
    os.makedirs(os.path.join(GOLDEN, "wifi"), exist_ok=True)
    assert_golden("wifi", f"{case}.txt", record(b))


def test_one_radio_shares_it(tmp_path):
    b = one_radio(tmp_path)
    step(b, "wifi-sync", WIFI_LIST="Bespin::correct-horse")
    step(b, "ap-sync", AP_LIST="McNuggets::12345678")
    os.makedirs(os.path.join(GOLDEN, "wifi"), exist_ok=True)
    assert_golden("wifi", "ap-sync-one-radio.txt", record(b))
