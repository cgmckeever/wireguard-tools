"""What router.sh leaves on an OpenWrt box, pinned (review 1795999646 M1): after each scenario,
the committed network and firewall packages (sections in order, as uci keeps them), the
service calls (reloads, enables, ifup/ifdown) and wrt's own files, under
tests/golden/router/<case>.txt. Recorded from router.sh as it decided everything on the box,
the baseline wrt-ctl's rendered uci batch must leave the same. UPDATE_GOLDEN=1 rewrites them,
for a deliberate change: read the diff."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from conftest import GOLDEN, assert_golden
from openwrt.harness import SHELL, Box
from test_openwrt_shell import CONF, fresh_router

ONE = f"@@@ wg_dengar_wp dengar.warp.r1\n{CONF}"
TWO = ONE + "@@@ wg_boba boba.r1\n" + CONF.replace("dengar.example", "boba.example").replace(
    "# wireguard-tools client: warp.r1 on dengar",
    "# wireguard-tools client: r1 on boba\n# device-network: 10.9.2.0/24")
# Configs from two servers, each with its own device network: both are let in.
BOTH = TWO.replace("# wireguard-tools client: warp.r1 on dengar",
                   "# wireguard-tools client: warp.r1 on dengar\n# device-network: 10.9.1.0/24")
SERVICE = ("init.d/", "ubus call network reload", "ifup ", "ifdown ")
NOTES = ("etc/wrt/active", "etc/wrt/killswitch", "etc/wrt/lan-wan-was")
WATCHED = ("etc/wrt/", "etc/init.d/wrt", "etc/hotplug.d/", "etc/rc.d/wrt", "usr/share/nftables.d/")


def shown(b: Box, pkg: str) -> str:
    """The package as committed, in uci show's form (anonymous sections as @type[n])."""
    secs = b.committed(pkg)
    out = []
    for s in secs:
        n = s["name"] if not s["anon"] else f"@{s['type']}[{[x for x in secs if x['type'] == s['type']].index(s)}]"
        out.append(f"{pkg}.{n}={s['type']}")
        for o, v in s["opts"].items():
            out.append(f"{pkg}.{n}.{o}=" + (" ".join(f"'{x}'" for x in v) if isinstance(v, list) else f"'{v}'"))
    return "\n".join(out) + "\n"


def files(b: Box) -> str:
    """wrt's files on the box with their modes, and the small notes' text (the tunnels' configs
    are the device's, sent as they are)."""
    out = []
    for d, _, names in sorted(os.walk(b.root)):
        for n in sorted(names):
            p = os.path.join(d, n)
            rel = os.path.relpath(p, b.root)
            if rel.startswith(WATCHED):
                # etc/rc.d/: the fake init's enable marks, made with whatever umask ran it
                mode = "enabled" if rel.startswith("etc/rc.d/") else oct(os.stat(p).st_mode & 0o777)
                out.append(f"{mode} {rel}")
                if rel.endswith((".nft", ".desc")) or rel in NOTES:
                    out.append("    " + Path(p).read_text().rstrip("\n").replace("\n", "\n    "))
    return "\n".join(out) + "\n"


def record(b: Box) -> str:
    calls = [c for c in b.calls() if c.startswith(SERVICE)]
    text = (f"--- network\n{shown(b, 'network')}--- firewall\n{shown(b, 'firewall')}"
            f"--- service calls (the last step)\n" + "".join(c + "\n" for c in calls) + f"--- files\n{files(b)}")
    return text.replace(os.path.realpath(b.root), "<box>").replace(str(b.root), "<box>")


def last(b: Box, *step, **settings) -> None:
    """One more router.sh step, its calls the ones recorded."""
    (b.root / "calls.log").write_text("")
    rc, _, err = b.router(*step, **settings)
    assert rc == 0, err


def wrt(b: Box, *args: str) -> None:
    """The wrt helper (use, killswitch) under umask 077, as router.sh runs it: the files it
    writes then have the same modes whoever runs the suite."""
    r = subprocess.run([*SHELL, str(b.root / "usr/local/sbin/wrt"), *args], capture_output=True, text=True,
                       env=b.env(), cwd=b.root, timeout=60, preexec_fn=lambda: os.umask(0o077))
    assert r.returncode == 0, r.stderr


def legacy(b: Box) -> None:
    """A router an older wrt set up: wr_block_up, a wr_block to wan only (on), a source-based
    wr_lan, a wr_dns6 of the wrong kind, a rule of the router's ahead of wrt's, and the note of
    the LAN-to-wan paths it switched off."""
    last(b, "sync", TUNNELS=ONE)
    b.uci("set firewall.wr_block_up=rule", "set firewall.wr_block_up.src=lan",
          "set firewall.wr_block.dest=wan", "set firewall.wr_block.enabled=1",
          "reorder firewall.@rule[2]=0",
          "set network.wr_lan.src=192.168.1.0/24", "set network.wr_dns6=rule", "set network.wr_dns6.mark=0x1",
          "add firewall forwarding", "set firewall.@forwarding[2].src=lan", "set firewall.@forwarding[2].dest=wan",
          "set firewall.@forwarding[2].enabled=0")
    b.write("etc/wrt/lan-wan-was", "@forwarding[2] -\n")


SCENARIOS = {
    "sync": lambda b: last(b, "sync", TUNNELS=ONE),
    "sync-two-devnet": lambda b: last(b, "sync", TUNNELS=TWO),
    "sync-two-servers": lambda b: last(b, "sync", TUNNELS=BOTH),
    "sync-again": lambda b: (last(b, "sync", TUNNELS=ONE), last(b, "sync", TUNNELS=ONE)),
    "sync-killswitch-on": lambda b: (last(b, "sync", TUNNELS=ONE), wrt(b, "killswitch", "on"),
                                     last(b, "sync", TUNNELS=ONE)),
    "sync-in-use-changed": lambda b: (last(b, "sync", TUNNELS=ONE), wrt(b, "use", "wg_dengar_wp"),
                                      last(b, "sync", TUNNELS=ONE.replace("MTU = 1280", "MTU = 1420"))),
    "sync-one-dropped": lambda b: (last(b, "sync", TUNNELS=TWO), last(b, "sync", TUNNELS=ONE)),
    "sync-empty": lambda b: (last(b, "sync", TUNNELS=ONE), wrt(b, "use", "wg_dengar_wp"), last(b, "sync", TUNNELS="")),
    "sync-legacy": lambda b: (legacy(b), last(b, "sync", TUNNELS=ONE)),
    "sync-foreign-last": lambda b: (last(b, "sync", TUNNELS=ONE), b.uci(
        "set network.wg_zz=interface", "set network.wg_zz.proto=wireguard", "set network.wg_zz_peer=wireguard_wg_zz",
        "set network.wg_zz_peer.description='mine'"), last(b, "sync", TUNNELS=ONE)),
    "undo": lambda b: (last(b, "sync", TUNNELS=TWO), last(b, "undo")),
    "undo-legacy": lambda b: (legacy(b), last(b, "undo")),
}


@pytest.mark.parametrize("case", sorted(SCENARIOS))
def test_router_leaves_what_the_golden_says(case, tmp_path):
    b = fresh_router(tmp_path)
    SCENARIOS[case](b)
    os.makedirs(os.path.join(GOLDEN, "router"), exist_ok=True)
    assert_golden("router", f"{case}.txt", record(b))


@pytest.mark.parametrize("case", ["sync-two-devnet", "sync-two-servers", "sync-legacy"])
def test_a_second_sync_changes_no_setting_and_reloads_no_firewall(case, tmp_path):
    b = fresh_router(tmp_path)
    SCENARIOS[case](b)
    before = (shown(b, "network"), shown(b, "firewall"), files(b))
    payload = {"sync-two-devnet": TWO, "sync-two-servers": BOTH}.get(case, ONE)
    last(b, "sync", TUNNELS=payload)
    assert (shown(b, "network"), shown(b, "firewall"), files(b)) == before
    assert "init.d/firewall reload" not in b.calls()

