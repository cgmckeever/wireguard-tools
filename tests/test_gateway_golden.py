"""What gateway.sh writes on a gateway, pinned byte for byte (review 1795999646 H1): the baseline the Python
port (`wgt gateway`, H2) must reproduce. Each case runs `gateway.sh link` as tpk-ctl streams it (the settings,
ids.sh, gateway.sh) on a fake Debian gateway: its absolute paths inside a test root (the OpenWrt harness's
rooted()), stand-ins for ip / wg / iptables / systemctl / ufw / ss. Every file it leaves under /etc and /usr
(but the private and public keys, which are random) is compared with tests/golden/gateway/<case>/.
UPDATE_GOLDEN=1 rewrites them, for a deliberate change: read the diff before committing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import GOLDEN, assert_golden
from openwrt.harness import FAKES, IPTABLES_FAKE, SHELL, TPK, rooted

STUBS = {
    "systemctl": "exit 0",
    "ufw": 'case "$1" in status) echo "Status: inactive" ;; esac; exit 0',
    "ss": "exit 0",                       # nothing listening
    "wg-quick": "exit 0",
    "ping": "exit 0",
    "wgt": "exit 0",                      # TPK_ROUTING=wgt needs wgt present
}

BASE = {"PUCK_NAME": "puck1", "GATEWAY_NAME": "bossk", "TPK_LINK": "10.99.0.8/30", "PUCK_PORT": "51825",
        "PUCK_PUBKEY": "pk-of-the-puck=", "WG_IF": "wg0", "TPK_LINK_AVOID": "", "TPK_DISABLED": ""}
CASES = {
    "wgt": {"TPK_ROUTING": "wgt"},
    "tpk": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5 10.20.30.9", "WG_SUBNET": "10.20.30.0/24"},
    "tpk-ipv6": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5", "CLIENT_IP6S": "fd00:20:30::5",
                     "WG_SUBNET": "10.20.30.0/24 10.20.31.0/24"},
    "tpk-disabled": {"TPK_ROUTING": "tpk", "CLIENT_IPS": "10.20.30.5", "WG_SUBNET": "10.20.30.0/24",
                     "TPK_DISABLED": "yes"},
}


class Gateway:
    """A fake Debian gateway under <tmp>/gw."""

    def __init__(self, tmp: Path):
        self.root = tmp / "gw"
        self.bin = tmp / "bin"
        for d in ("etc/wireguard", "etc/systemd/system", "usr/local/sbin", "state"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "calls.log").write_text("")
        self.bin.mkdir()
        for name, body in STUBS.items():
            p = self.bin / name
            p.write_text(f'#!/bin/sh\necho "{name} $*" >> "$OWRT_ROOT/calls.log"\n{body}\n')
            p.chmod(0o755)
        for name in ("iptables", "ip6tables"):
            p = self.bin / name
            p.write_text(IPTABLES_FAKE)
            p.chmod(0o755)

    def run(self, step: str, settings: dict) -> subprocess.CompletedProcess:
        text = "".join(f"{k}='{v}'\n" for k, v in settings.items())
        text += (TPK / "ids.sh").read_text() + (TPK / "gateway.sh").read_text()
        env = {"PATH": f"{self.bin}:{FAKES}:/usr/bin:/bin", "OWRT_ROOT": str(self.root), "HOME": str(self.root),
               "LC_ALL": "C", "IPT_STATE": str(self.root / "ipt.json")}
        return subprocess.run([*SHELL, "-s", "--", step], input=rooted(text, self.root), capture_output=True,
                              text=True, env=env, timeout=60)

    def files(self) -> dict:
        """Every file written under etc/ and usr/ (keys left out: random), root-relative, the test root
        taken out of their text, with their modes."""
        out = {}
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root).as_posix()
            if not p.is_file() or not rel.startswith(("etc/", "usr/")) or rel.endswith((".key", ".pub")):
                continue
            out[rel] = (p.read_text().replace(str(self.root), ""), oct(p.stat().st_mode & 0o777))
        return out

    def iptables(self) -> dict:
        p = self.root / "ipt.json"
        return json.loads(p.read_text()) if p.exists() else {}


def golden_name(rel: str) -> str:
    return rel.replace("/", "__")


@pytest.mark.parametrize("case", sorted(CASES))
def test_link_writes_what_the_golden_files_say(case, tmp_path):
    gw = Gateway(tmp_path)
    r = gw.run("link", {**BASE, **CASES[case]})
    assert r.returncode == 0, r.stderr
    assert "PUBKEY=pub-" in r.stdout
    files = gw.files()
    os.makedirs(os.path.join(GOLDEN, "gateway", case), exist_ok=True)
    listing = "".join(f"{mode} {rel}\n" for rel, (_, mode) in files.items())
    assert_golden(f"gateway/{case}", "FILES", listing)            # which files, and their modes
    for rel, (text, _) in files.items():
        assert_golden(f"gateway/{case}", golden_name(rel), text)
    for name in ("wgpk_puck1.key", "wgpk_puck1.pub"):
        assert (gw.root / "etc/wireguard" / name).stat().st_mode & 0o777 == (0o600 if name.endswith(".key") else 0o600)


@pytest.mark.parametrize("case", sorted(CASES))
def test_link_twice_changes_nothing_the_second_time(case, tmp_path):
    gw = Gateway(tmp_path)
    settings = {**BASE, **CASES[case]}
    assert gw.run("link", settings).returncode == 0
    before = gw.files()
    r = gw.run("link", settings)
    assert r.returncode == 0, r.stderr
    assert gw.files() == before
    assert "wrote " not in r.stderr                              # put saw every file unchanged


@pytest.mark.parametrize("case", sorted(CASES))
def test_undo_leaves_nothing_of_the_link(case, tmp_path):
    gw = Gateway(tmp_path)
    settings = {**BASE, **CASES[case]}
    assert gw.run("link", settings).returncode == 0
    r = gw.run("undo", settings)
    assert r.returncode == 0, r.stderr
    assert gw.files() == {}
    assert not any(gw.iptables().get(t, {}).get(c) for t in gw.iptables() for c in gw.iptables()[t])
