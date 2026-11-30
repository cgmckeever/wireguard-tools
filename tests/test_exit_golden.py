"""What tunnel-puck's exits put on a puck, pinned (review 1795999646 L1): tunnel-puck-exit with
each target's rules (exit-debian.sh: iptables, exit-openwrt.sh: nft) for every mode, a jump
and the link, up, up again, after a move to another uplink (refresh) and down, under
tests/golden/exit/<target>-<case>.txt; and puck.sh jump's files for each jump. Recorded from
the scripts as they decide on the puck: their inputs are what the puck has at that moment
(the uplink, its subnet, the link's own address), read when wg-quick or the network-change
hook runs them, with no tpk-ctl there. UPDATE_GOLDEN=1 rewrites them: read the diff."""

from __future__ import annotations

import json
import os
import re

import pytest
from conftest import GOLDEN, assert_golden
from openwrt.harness import SHELL, TPK, rooted
from test_puck_shell import EXIT, Puck

CASES = {                                 # interface, mode and map as its PostUp line gives them
    "egress": ("wgpke_bossk", "egress", ""),
    "egress-lan": ("wgpka_bossk", "egress+lan", "10.100.2.0/24"),
    "lan": ("wgpkl_bossk", "lan", "10.100.2.0/24"),
    "link": ("wgpk_bossk", "egress", ""),
}


def installed(puck: Puck, target: str):
    text = (TPK / "tunnel-puck-exit").read_text().replace("# @rules@\n", (TPK / f"exit-{target}.sh").read_text(), 1)
    return puck.write(EXIT[1:], rooted(text, puck.root), 0o755)


def snapshot(puck: Puck, target: str, since: int) -> str:
    """The rules now (iptables: every table and chain; nft: what each transaction said and the
    other nft calls since <since>) and the exit's state files."""
    if target == "debian":
        p = puck.root / "ipt.json"
        db = json.loads(p.read_text()) if p.exists() else {}
        body = "".join(f"{t} {c}: {r}\n" for t in sorted(db) for c in sorted(db[t]) for r in db[t][c])
    else:
        calls = [c for c in puck.calls()[since:] if c.startswith("nft ")]
        body = "".join(c + "\n" for c in calls) + "--- nft -f\n" + (puck.file("nft.in") or "")
        (puck.root / "nft.in").write_text("")
    state = "".join(f"{p.name}: {p.read_text()}" for p in sorted((puck.root / "run").glob("tunnel-puck-exit.*"))
                    if not p.name.endswith(".lock"))
    return body + "--- state\n" + state


@pytest.mark.parametrize("target", ["debian", "openwrt"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_an_exit_puts_what_the_golden_says(target, case, tmp_path):
    ifc, mode, lanmap = CASES[case]
    puck = Puck(tmp_path)
    script = installed(puck, target)
    args = [mode] + ([lanmap] if lanmap else [])
    puck.write(f"etc/wireguard/{ifc}.conf", f"[Interface]\nPostUp = {script} up %i {' '.join(args)}\n")
    puck.state(route="default via 192.168.3.1 dev phy0-sta0\n", **{"addr_phy0-sta0": "192.168.3.2/24",
                                                                     f"addr_{ifc}": "10.99.0.10/30"})
    puck.up(ifc)
    run = lambda *a: puck._run([*SHELL, str(script), *a])             # noqa: E731
    out = []
    for title, argv, change in (("up", ["up", ifc, *args], None), ("up again", ["up", ifc, *args], None),
                                ("refresh, on eth1 now", ["refresh"], {"route": "default via 192.168.50.1 dev eth1\n",
                                                                       "addr_eth1": "192.168.50.7/24"}),
                                ("down", ["down", ifc], None)):
        if change:
            puck.state(**change)
        mark = len(puck.calls())
        rc, _, err = run(*argv)
        assert rc == 0, err
        out.append(f"=== {title}\n{snapshot(puck, target, mark)}")
    os.makedirs(os.path.join(GOLDEN, "exit"), exist_ok=True)
    assert_golden("exit", f"{target}-{case}.txt", "".join(out).replace(str(puck.root), "<puck>"))


def keyless(text: str) -> str:
    return re.sub(r"(PrivateKey|PublicKey) = \S+", r"\1 = <key>", text)


@pytest.mark.parametrize("jump", ["main", "lan", "lanonly"])
def test_a_jump_is_made_as_the_golden_says(jump, tmp_path):
    puck = Puck(tmp_path)
    rc, out, err = puck.step("jump", jump)
    assert rc == 0, err
    files = sorted((puck.root / "etc/wireguard").glob("*.conf"))
    text = f"--- stdout\n{out}" + "".join(
        f"--- {oct(p.stat().st_mode & 0o777)} {p.relative_to(puck.root)}\n{keyless(p.read_text())}" for p in files)
    os.makedirs(os.path.join(GOLDEN, "exit"), exist_ok=True)
    assert_golden("exit", f"jump-{jump}.txt", text.replace(str(puck.root), "<puck>"))
