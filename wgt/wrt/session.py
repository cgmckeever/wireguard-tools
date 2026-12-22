"""One wrt-ctl run's router: its settings, how it's reached, router.sh run on it, the helper
and LuCI page installed there, and the box as the shared Wi-Fi commands see it
(wgt/ctl/applwifi.py)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

from ..ctl import appliance, home, pucknet
from ..ctl.applctl import (
    SSH_KEEPALIVE,
    die,
    dry_run,
    log,
    now_setting,
    q,
    read_settings,
    shown,
    step_failed,
    tty_line,
)
from ..errors import WgtError
from .core import (
    AS_ROOT,
    HELPER,
    LUCI_FILES,
    PORT_HELPER,
    PROG,
    SENT,
    box_settings,
    device_configs,
    helper_text,
    routers,
    store,
    tunnel_names,
)


class Wrt:
    def __init__(self, repo: str):
        self.repo = repo
        self.scripts = os.path.join(repo, "appliances", "routers", "openwrt", "scripts")
        self.wgt_ctl = os.path.join(repo, "bin", "wgt-ctl")
        self.dry = dry_run()
        self.name = ""
        self.conf = ""
        self.ssh = ""
        self.ssh_opts: List[str] = []                 # pucknet's, when that's the way in
        self.reached = False
        self.extra: Dict[str, str] = dict.fromkeys(SENT, "")

    def load(self, name: str) -> None:
        if not home.box_name_ok(name):
            die(f"a router's name is its device name: a-z, 0-9 and -, starting with a letter (got: {name})")
        self.name, self.conf = name, os.path.join(store(home.router_dir, name), "router.conf")
        if not os.path.exists(self.conf):
            die(f"no router '{name}': {shown(self.conf)} doesn't exist (configured: {' '.join(routers())}; "
                f"{PROG} new {name} <address>)")
        log(f"router: {name} ({shown(self.conf)})")
        os.chmod(os.path.dirname(self.conf), 0o700)
        os.chmod(self.conf, 0o600)
        found = read_settings(self.conf)
        self.ssh = found.get("SSH", "")
        if not self.ssh or "<" in self.ssh:
            die(f"SSH in {shown(self.conf)} is empty or still the example")
        self.extra["DEVICE"] = name
        self.box = box_settings(found, shown(self.conf))
        self.extra.update(BOX_HTTPS=self.box["HTTPS"], BOX_PROACTIVE=self.box["TRAVELMATE_PROACTIVE"],
                          BOX_WG_WATCHDOG=self.box["WG_WATCHDOG"], BOX_LOG_KB=self.box["LOG_KB"])
        self.extra["WANT_WIFI"] = "1" if os.path.exists(self.wifi_file()) else ""

    def wifi_file(self) -> str:
        """The box's Wi-Fi list (fleet/appliances/<name>/wifi.conf), the same one tpk-ctl reads."""
        return store(home.appliance_wifi, self.name)

    def tunnels(self, have: Optional[Dict[str, str]] = None) -> List[Tuple[str, str]]:
        return tunnel_names(device_configs(self.name), self.name, have)

    def router_tunnels(self) -> Dict[str, str]:
        """The router's tunnels now (router.sh names): "fp:<key fingerprint>" -> name, and
        description -> name."""
        if self.dry:
            return {}
        rc, text = self.run("names", capture=True)
        self.must(rc)
        have = {}
        for line in text.splitlines():
            f = line.split(" ", 2)
            if len(f) == 3 and f[2].startswith("wrt: "):
                have[f[2][len("wrt: "):]] = f[0]
                if f[1] != "-":
                    have[f"fp:{f[1]}"] = f[0]
        return have

    def pick_tunnel(self) -> str:
        """use with no tunnel, at a terminal: one of the router's own tunnels by the names it
        has (router.sh names: a renamed config keeps its old one, a clash gets a digit, so
        they're never worked out here), or none."""
        rc, text = self.run("names", capture=True)
        self.must(rc)
        rows = [(f[0], f[2][len("wrt: "):]) for f in (line.split(" ", 2) for line in text.splitlines())
                if len(f) == 3 and f[2].startswith("wrt: ")]
        if not rows:
            die(f"{self.name} has no tunnels of wrt's ({PROG} {self.name} sync puts them there)")
        rows.append(("none", "no tunnel"))
        print("Which tunnel?", file=sys.stderr)
        for i, (t, desc) in enumerate(rows, 1):
            print(f"  {i}) {t}  ({desc})", file=sys.stderr)
        answer = tty_line("[number or name]: ")
        names = [t for t, _ in rows]
        if answer.isdigit() and 0 < int(answer) <= len(rows):
            return names[int(answer) - 1]
        if answer in names:
            return answer
        die(f"no tunnel '{answer}' (one of: {' '.join(names)})" if answer else "no tunnel chosen")
        return ""   # not reached: die stops

    # --- reaching it ---

    def probe(self, *args: str) -> bool:
        return subprocess.run(["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", *args, "true"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    def reach(self) -> None:
        """Once per run, for a router with a pucknet slot: SSH (router.conf's), else its
        pucknet address (this computer on a box it's cabled to), its key under its own alias."""
        if self.reached or self.dry:
            return
        self.reached = True
        addr = pucknet.reach_address(self.name)
        if not addr or self.probe(self.ssh):
            return
        user = self.ssh.split("@", 1)[0] + "@" if "@" in self.ssh else ""
        opts = ["-o", f"HostKeyAlias={pucknet.ssh_alias(self.name)}", "-o", "StrictHostKeyChecking=accept-new"]
        if self.probe(*opts, user + addr):
            log(f"router: {user + addr}, via pucknet ({self.ssh} didn't answer)")
            self.ssh, self.ssh_opts = user + addr, opts

    def ssh_argv(self, *flags: str) -> List[str]:
        self.reach()
        return ["ssh", *flags, *SSH_KEEPALIVE, *self.ssh_opts, self.ssh]

    def to(self, remote: str, input_text: Optional[str] = None, capture: bool = False) -> subprocess.CompletedProcess:
        sys.stdout.flush()
        return subprocess.run(self.ssh_argv() + [remote], input=input_text, text=True,
                              stdout=subprocess.PIPE if capture else None)

    def run(self, step: str, *args: str, capture: bool = False) -> Tuple[int, str]:
        """router.sh <step> there as root, after its settings and openwrt-lib.sh."""
        joined = " ".join(q(a) for a in args)
        if self.dry:
            log(f"[dry-run] on {self.ssh}: router.sh {step} {joined}")
            return 0, ""
        text = "".join(f"{k}={q(v)}\n" for k, v in self.extra.items()) + now_setting()
        for part in ("openwrt-lib.sh", "router.sh"):
            with open(os.path.join(self.scripts, part), encoding="utf-8") as f:
                text += f.read()
        r = self.to(f"{AS_ROOT} sh -s -- {step} {joined}", input_text=text, capture=capture)
        self.last_step = f"router.sh {step} on {self.name}"
        return r.returncode, r.stdout or ""

    def note_appliance(self) -> None:
        """What the box is, in its README.md's block (appliance.py): for people, never read."""
        if self.dry:
            return
        r = self.to("sh -s", input_text=appliance.PROBE, capture=True)
        found = appliance.parse(r.stdout or "")
        if r.returncode == 0 and found:
            try:
                log(f"noted in {shown(appliance.update_readme(self.name, found, 'wrt-ctl check'))}")
            except WgtError as e:
                log(f"WARN: {e}")

    def clock_check(self) -> None:
        """The router's clock against this machine's: a router without a battery keeps its
        image's date until it reaches a time server (init sets it)."""
        if self.dry:
            return
        r = self.to("date +%s", capture=True)
        said = (r.stdout or "").strip()
        if r.returncode or not re.fullmatch(r"[0-9]+", said):
            return
        off = int(said) - int(time.time())
        if abs(off) > 86400:
            print(f"WARN  the router's clock is {abs(off) // 86400} days {'ahead' if off > 0 else 'behind'}: "
                  "init sets it from the internet (package lists and TLS need it)")
            sys.stdout.flush()

    def must(self, rc: int) -> None:
        """A step that failed ends the run with its code, saying which step (it said why)."""
        if rc:
            raise step_failed(rc, getattr(self, "last_step", ""))

    def place(self, local: str, remote: str, mode: str, luci: bool = False) -> None:
        """appliances/routers/openwrt/scripts/<local> on the router as <remote>, written whole then moved;
        luci: only where LuCI is installed."""
        if self.dry:
            log(f"[dry-run] on {self.ssh}: install {remote}")
            return
        new, only = f"{remote}.new", ("[ -d /www/luci-static ] || exit 0; " if luci else "")
        place = (f"sh -c '{only}mkdir -p {os.path.dirname(remote)} && cat > {new} && chmod {mode} {new} "
                 f"&& mv -f {new} {remote}'")
        if local == "wrt":
            text = helper_text(self.scripts)             # with openwrt-lib.sh's owrt_takes_default in it
        else:
            with open(os.path.join(self.scripts, local), encoding="utf-8") as f:
                text = f.read()
        self.must(self.to(f"{AS_ROOT} {place}", input_text=text).returncode)

    def install(self) -> None:
        """The wrt helper, the box's port helper (owrt-port, tpk-ctl's too), and LuCI's
        WireGuard Routing page where LuCI is."""
        self.place("wrt", HELPER, "755")
        self.place("owrt-port", PORT_HELPER, "755")
        for local, remote, mode in LUCI_FILES:
            self.place(local, remote, mode, luci=True)
        if not self.dry:
            refresh = "rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache; /etc/init.d/rpcd reload"
            self.must(self.to(f"{AS_ROOT} sh -c '[ -d /www/luci-static ] || exit 0; {refresh}'").returncode)

    def pucknet_run(self) -> None:
        """pucknet on the router (openwrt-lib.sh's owrt_pucknet): its slot (given now if it has
        none), the helper, then its keys and the peers file on stdin (rule 6)."""
        if self.dry:
            log(f"[dry-run] pucknet: {self.name}'s slot from {shown(home.pucknet_file())}, the helper, "
                "router.sh pucknet")
            return
        fleet, _, notes = pucknet.slot_for(self.name, True, time.strftime("%Y-%m-%d"))
        for n in notes:
            log(n)
        self.place(os.path.join(self.repo, *pucknet.HELPER), pucknet.HELPER_PATH, "755")
        sent = pucknet.settings(fleet, self.name, self.repo)
        self.extra.update(sent)
        try:
            self.must(self.run("pucknet")[0])
        finally:
            for k in sent:
                self.extra.pop(k, None)

    def wgt(self, server: str, *args: str) -> int:
        if self.dry:
            log(f"[dry-run] bin/wgt-ctl {server} {' '.join(args)}")
            return 0
        sys.stdout.flush()
        return subprocess.run([self.wgt_ctl, server, *args]).returncode

    # --- commands ---

    # --- the box, as the shared Wi-Fi and access-point commands see it (wgt/ctl/applwifi.py) ---

    def box_name(self) -> str:
        return self.name

    def box_kind(self) -> str:
        return "router"

    def box_step(self, step: str, *args: str, capture: bool = False) -> Tuple[int, str]:
        return self.run(step, *args, capture=capture)

    def box_takes_over(self) -> bool:
        return True                          # a router's Wi-Fi is Travelmate's

    def example(self, name: str) -> str:
        return os.path.join(self.repo, "appliances", f"{name}.example")

