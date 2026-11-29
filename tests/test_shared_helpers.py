"""The shell helpers each appliance stream defines for itself stay one rule (ENGINEERING-STANDARDS §3).

Each script tpk-ctl or wrt-ctl streams is self-contained: openwrt-lib.sh expects "the target's own
script" to define log, die, need and put first (its header), puck-lib.sh also serves Debian pucks (no
openwrt-lib.sh there), and gateway.sh runs on another host. So the helpers have three copies; these
tests keep the copies the same rule, so a fix to one can't silently miss the others."""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = {
    "router.sh": REPO / "appliances/routers/openwrt/scripts/router.sh",
    "puck-lib.sh": REPO / "appliances/tunnel-puck/scripts/puck-lib.sh",
    "gateway.sh": REPO / "appliances/tunnel-puck/scripts/gateway.sh",
}


def definition(name: str, text: str) -> str:
    """A shell function's whole definition: one line (`f() { ... }`) or up to its closing `}` line."""
    one = re.search(rf"^{name}\(\) \{{.*\}}$", text, re.M)
    if one:
        return one.group(0)
    many = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", text, re.M | re.S)
    assert many, f"no {name}() in the script"
    return many.group(0)


def defs(name: str) -> dict:
    return {k: definition(name, p.read_text(encoding="utf-8")) for k, p in SCRIPTS.items()}


def test_log_and_need_are_one_rule_in_every_stream():
    for name in ("log", "need"):
        got = defs(name)
        assert len(set(got.values())) == 1, f"{name}() differs between {sorted(got)}: {got}"


def test_die_is_the_same_apart_from_the_script_it_names():
    got = defs("die")
    shapes = {re.sub(r"printf '[a-z.-]+\.sh: ", "printf '<script>: ", d) for d in got.values()}
    assert len(shapes) == 1, f"die() differs beyond its script name: {got}"


def test_put_is_one_rule_in_every_stream():
    """One atomic write everywhere: beside the target, then a rename (a dot file, which hotplug's and
    init's lists skip). puck-lib.sh and gateway.sh also set CHANGED=1, which their callers read to
    restart a link (router.sh tracks its changes by other names: FW_CHANGED, CHANGED_TUNNELS); apart
    from that flag, the three are the same."""
    got = defs("put")
    for k in ("puck-lib.sh", "gateway.sh"):
        assert "CHANGED=1; " in got[k], f"{k}'s put no longer sets CHANGED"
        assert got["router.sh"] == got[k].replace("CHANGED=1; ", "", 1), f"{k}'s put differs from router.sh's"
