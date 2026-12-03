"""puck.sh's targets keep one shape: each puck-<target>.sh defines every function
puck-lib.sh lists (and only those target_ ones), puck.sh calls no other target_
function, and every puck-side script parses."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "appliances" / "tunnel-puck" / "scripts"
TARGETS = sorted(p.name for p in SCRIPTS.glob("puck-*.sh") if p.name != "puck-lib.sh")


def listed() -> set:
    """The target functions puck-lib.sh's header lists (target_wifi_list|add|... expanded)."""
    names = set()
    for line in (SCRIPTS / "puck-lib.sh").read_text().splitlines():
        m = re.match(r"#\s+(target_[a-z_]+)((?:\|[a-z_]+)*)", line)
        if m:
            stem = m.group(1)
            names.add(stem)
            if m.group(2):
                base = stem.rsplit("_", 1)[0]
                names.update(f"{base}_{tail}" for tail in m.group(2).strip("|").split("|"))
    return names


def defined(path: Path) -> set:
    return set(re.findall(r"^(target_[a-z_]+)\(\)", path.read_text(), re.M))


def test_the_list_is_read():
    assert {"target_init", "target_wg_apply", "target_wifi_list", "target_wifi_remove", "target_undo"} <= listed()


@pytest.mark.parametrize("target", TARGETS)
def test_each_target_defines_the_list(target):
    assert defined(SCRIPTS / target) == listed(), target


def test_puck_sh_calls_only_listed_targets():
    called = set(re.findall(r"\b(target_[a-z_]+)\b", (SCRIPTS / "puck.sh").read_text()))
    assert called <= listed()


@pytest.mark.parametrize("script", ["ids.sh", "puck-lib.sh", *TARGETS, "puck.sh", "tunnel-puck-exit",
                                    "tunnel-puck-port", "luci/tunnel-puck-status"])
def test_parses(script):
    r = subprocess.run(["sh", "-n", str(SCRIPTS / script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_the_openwrt_library_parses():
    lib = SCRIPTS.parent.parent / "routers" / "openwrt" / "scripts" / "openwrt-lib.sh"
    r = subprocess.run(["sh", "-n", str(lib)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_tunnel_puck_status_as_installed_has_the_wifi_state():
    """tpk-ctl installs tunnel-puck-status with openwrt-lib.sh's owrt_wifi_state put in (its
    one home): the function is there, called, and the result parses."""
    from wgt.ctl.applctl import with_lib
    lib_dir = SCRIPTS.parent.parent / "routers" / "openwrt" / "scripts"
    text = with_lib((SCRIPTS / "luci" / "tunnel-puck-status").read_text(), str(lib_dir), ("owrt_wifi_state",))
    assert "owrt_wifi_state() {" in text and "@wifi_state@" not in text
    assert text.rstrip().endswith("owrt_wifi_state")
    r = subprocess.run(["sh", "-n"], input=text, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
