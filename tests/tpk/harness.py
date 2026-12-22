"""Runs bin/tpk-ctl against a scratch store with stand-ins for ssh and wgt-ctl
(fake.py), and gives back what it did as one text: exit code, output, every call
it made, and the settings files it changed. The goldens were first recorded from
the shell tpk-ctl.sh this replaced (before commit "tpk-ctl in Python"), so they
pin the behaviour it had; the few changes since are deliberate fixes."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).resolve().parent / "fake.py"

BASE_REPLIES = {
    "probe": {},
    "script": {
        "puck.sh link": ["PUBKEY=puck-public-key=\n", 0],
        "puck.sh test-link": ["PASS  the link answers\n", 0],
        "puck.sh test": ["PASS  uplink eth0\n", 0],
        "puck.sh status": ["UPLINK=eth0\nLAN=192.168.3.0/24\nOWN_LAN=10.20.30.0/24\nWIFI=Bespin\nIP=203.0.113.7\n"
                           "HS wgpk_boba 41\nHS wgpke_boba none\n", 0],
        "puck.sh jump main": ["JUMPFILE=/etc/wireguard/jump-main.conf\n", 0],
        "puck.sh jump lanonly": ["JUMPFILE=/etc/wireguard/jump-lo.conf\nLAN=10.100.1.0/24\n"
                                 "PUCK_LAN=192.168.3.0/24\n", 0],
        "puck.sh jump pucklan": ["JUMPFILE=/etc/wireguard/jump-pl.conf\nLAN=192.168.101.0/24\n"
                                 "PUCK_LAN=10.20.30.0/24\n", 0],
        "puck.sh lan": ["LAN=192.168.3.0/24\n", 0],
        "puck.sh own-lan": ["LAN=10.20.30.0/24\n", 0],
        "puck.sh mode": ["MODE=egress\n", 0],
        "puck.sh wifi-list": ["Bespin  (in use)\n", 0],
        "wgt gateway pick": ["LINK=10.99.0.8/30\nPORT=51823\n", 0],
        "wgt gateway link": ["PUBKEY=gateway-public-key=\n", 0],
        "wgt gateway test": ["PASS  the gateway's end\n", 0],
        "wgt gateway clients": ["CLIENT 10.20.30.50 30 1000 2048\nCLIENT 10.20.30.51 missing 0 0\n", 0],
    },
    "wgt": {
        # As wgt prints it: CODE NAME STATE CLIENTS ENDPOINT (a name may say "up").
        "jump list": ["home    Home (backup)     idle   0   10.99.0.6:51825\n"
                      "home-l  Home (LAN only)   up (1 active)   1   10.99.0.6:51827\n", 0],
        "client list --tsv": ["home.iphone\thome\t-\t41s ago\t1.0M/2.0M\n"
                              "home-l.mac\thome-l\t-\tdisabled\t0/0\n"
                              "dengar.phone\t-\t-\t3m ago\t5M/9M\n", 0],
        "jump routes home-l": ["10.100.1.0/24\n", 0],
        "jump routes home-p": ["192.168.101.0/24\n", 0],
        "jump test home": ["jump home: plain traffic exits through the jump (ip=203.0.113.7)\n", 0],
    },
    "cmd": {"openwrt_release": ["debian\n", 0], "curl": ["ip=203.0.113.7\n", 0],
            "cat /etc/wireguard/": ["[Interface]\nPrivateKey = jumpkey\n", 0]},
}

GATEWAY_KEYS = [
    "TPK_ROUTING", "PUCK_PORT", "TPK_LINK", "GATEWAY_SSH", "GATEWAY_HOST", "CLIENT_IPS", "CLIENT_IP6S",
    "WG_IF", "WG_SUBNET", "WGT_SERVER", "JUMP_CODE", "JUMP_LABEL", "JUMP_LAN", "JUMP_LAN_CODE",
    "JUMP_LAN_LABEL", "JUMP_LANONLY", "JUMP_LANONLY_CODE", "JUMP_LANONLY_LABEL", "JUMP_PUCKLAN",
    "JUMP_PUCKLAN_CODE", "JUMP_PUCKLAN_LABEL", "JUMP_PUCKLAN_MAP", "TPK_DISABLED", "TPK_DISABLED_CONFIGS",
]


def fake_key(seed: str) -> str:
    """A WireGuard-shaped key (32 bytes, base64), the same for the same seed: wrt-ctl checks a
    config's keys before sending it."""
    import base64
    import hashlib
    return base64.b64encode(hashlib.sha256(seed.encode()).digest()).decode()


def settings(**values) -> str:
    return "".join(f'{k}="{v}"\n' for k, v in values.items())


def gateway(**values) -> str:
    return settings(**{k: values.get(k, "") for k in GATEWAY_KEYS})


class Bench:
    """A scratch repo layout, store and home, with the fakes on PATH."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.repo = tmp / "repo"
        self.store = tmp / "store"
        self.home = tmp / "home"
        self.fake = tmp / "fake"
        (self.repo / "bin").mkdir(parents=True)
        for name in ("wgt", "appliances"):
            (self.repo / name).symlink_to(REPO / name)
        for prog in ("tpk-ctl", "wrt-ctl"):
            (self.repo / "bin" / prog).symlink_to(REPO / "bin" / prog)
        (self.fake / "bin").mkdir(parents=True)
        for name in ("ssh", "ssh-keygen", "sleep", "cloudflared", "osascript"):
            (self.fake / "bin" / name).symlink_to(FAKE)
        # python3 (tpk-ctl's, wrt-ctl's and the fakes' #!/usr/bin/env python3): the one running the
        # tests, so CI's matrix Python runs them, and a Mac's /usr/bin/python3 (Xcode's stub, slow
        # to start each time) is never reached.
        (self.fake / "bin" / "python3").symlink_to(sys.executable)
        (self.repo / "bin" / "wgt-ctl").symlink_to(FAKE)
        self.home.mkdir()
        self.replies = json.loads(json.dumps(BASE_REPLIES))
        self.write_store()

    def write_store(self):
        for server, login in (("boba", "root@boba.test"), ("dengar", "root@dengar.test")):
            d = self.store / "fleet" / "servers" / server
            d.mkdir(parents=True)
            (d / "login").write_text(login + "\n")
        self.put("home/puck.conf", settings(SSH_LAN="pi@home.local", SSH_CLOUDFLARE="", CF_TOKEN_FILE=""))
        self.put("home/gateways/boba.conf", gateway(
            TPK_ROUTING="wgt", WGT_SERVER="boba", TPK_LINK="10.99.0.4/30", PUCK_PORT="51822",
            JUMP_LABEL="Home", JUMP_LANONLY="yes", WG_IF="wg0"))
        self.put("home/gateways/vps.conf", gateway(
            TPK_ROUTING="tpk", GATEWAY_SSH="root@vps.test", GATEWAY_HOST="vps.test",
            CLIENT_IPS="10.20.30.50 10.20.30.51", WG_IF="wg0"))
        self.put("mom/puck.conf", settings(SSH_LAN="pi@mom.local", SSH_CLOUDFLARE="", CF_TOKEN_FILE=""))
        # A router (wrt-ctl): its settings, and its device's configs in the store.
        r = self.store / "fleet" / "appliances" / "r1" / "router"
        r.mkdir(parents=True)
        (r / "router.conf").write_text('SSH="root@r1.lan"\n')
        c = self.store / "devices" / "r1" / "config"
        c.mkdir(parents=True)
        configs = (("dengar.warp.chi-us.r1", "chi-us"), ("dengar.r1", "host"), ("proton.chicago-US-IL-802.r1", ""))
        for name, exit_ in configs:
            (c / f"{name}.conf").write_text(
                f"# wireguard-tools client: {name.rsplit('.', 1)[0]} on {name.split('.')[0]}\n"
                f"# exit: {exit_}\n[Interface]\nPrivateKey = {fake_key(name)}\nAddress = 10.77.1.2/32\n"
                f"DNS = 1.1.1.1\n\n[Peer]\nPublicKey = {fake_key('server')}\nEndpoint = 203.0.113.9:51820\n"
                "AllowedIPs = 0.0.0.0/0\n")
        (c / "warped.x.r1.conf").write_text("[Interface]\n")

    def put(self, rel: str, text: str):
        """<puck>/<file>: the puck's settings (fleet/appliances/<puck>/puck/<file>), or its
        box's Wi-Fi lists (<puck>/wifi.conf, <puck>/ap.conf: fleet/appliances/<puck>/)."""
        name, rest = rel.split("/", 1)
        box = self.store / "fleet" / "appliances" / name
        p = box / rest if rest in ("wifi.conf", "ap.conf") else box / "puck" / rest
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def snapshot(self) -> dict:
        out = {}
        for root in (self.store / "fleet" / "appliances", self.home):
            for p in sorted(root.rglob("*")):
                if p.is_file() and "Library" not in p.relative_to(root).parts:   # the Mac's caches
                    out[str(p)] = p.read_text(errors="replace")
        return out

    def run(self, args, env=None, stdin="", prog="tpk-ctl") -> str:
        (self.fake / "replies.json").write_text(json.dumps(self.replies))
        (self.fake / "calls.log").write_text("")
        argv = [str(self.repo / "bin" / prog), *args]
        e = {"PATH": f"{self.fake / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.home),
             "WG_CONFIG_HOME": str(self.store), "FAKE_DIR": str(self.fake), "LC_ALL": "C", "TERM": "dumb",
             "PYTHONDONTWRITEBYTECODE": "1", "TPK_TEST_NOWAIT": "1"}
        e.update(env or {})
        before = self.snapshot()
        r = subprocess.run(argv, env=e, input=stdin, capture_output=True, text=True, timeout=60,
                           start_new_session=True)          # no controlling terminal: nothing asks
        after = self.snapshot()
        changed = []
        for path in sorted(set(before) | set(after)):
            if before.get(path) != after.get(path):
                rel = os.path.relpath(path, self.tmp)
                changed.append(f"{rel}: removed" if path not in after else f"{rel}:\n{after[path]}")
        calls = (self.fake / "calls.log").read_text()
        text = (f"--- exit {r.returncode}\n--- stdout\n{r.stdout}--- stderr\n{r.stderr}"
                f"--- calls\n{calls}--- files\n" + "".join(c if c.endswith("\n") else c + "\n" for c in changed))
        return self.normal(text)

    def normal(self, text: str) -> str:
        text = text.replace(str(self.tmp), "<T>").replace(os.path.realpath(self.tmp), "<T>")
        # pucknet's keys come from a secret made at random on the first run: masked where sent.
        text = re.sub(r"^.*PUCKNET_.*$", lambda m: re.sub(r"[A-Za-z0-9+/]{43}=", "<key>", m.group(0)), text, flags=re.M)
        text = re.sub(r"^(\| (?:Set up|\w+ code|Checked) \| )\d{4}-\d\d-\d\d(?: \d\d:\d\d)?", r"\1<WHEN>", text,
                      flags=re.M)
        return re.sub(r"\d{8}-\d{6}", "<STAMP>", text)


def fresh(tmp: Path) -> Bench:
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    return Bench(tmp)
