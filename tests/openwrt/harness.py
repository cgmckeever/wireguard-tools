"""The shell harness for what runs on an OpenWrt box (W2): openwrt-lib.sh with router.sh
or puck-openwrt.sh, and the wrt helper, under BusyBox sh when it's here (CI installs
it), else dash, the closest POSIX shell. Fakes (fakes/) stand in for uci, iwinfo, ubus,
ip, wg, ifup and the rest; the box's absolute paths (/etc, /var, /usr, /www, /tmp, /run)
are pointed into its own root, so nothing outside a test's tmp dir is touched."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OPENWRT = REPO / "appliances" / "routers" / "openwrt" / "scripts"
TPK = REPO / "appliances" / "tunnel-puck" / "scripts"
FAKES = HERE / "fakes"

# What a box's scripts are run with: BusyBox's sh (OpenWrt's ash) if it's here.
SHELL: List[str] = (["busybox", "sh"] if shutil.which("busybox")
                    else ["dash"] if shutil.which("dash") else ["sh"])

_ABS = re.compile(r"(?<![\w$.})/-])/(etc|var|usr|www|tmp|run|lib)/")

# Stand-ins for the init scripts the scripts call (a call is logged; enable/disable
# leave a mark that enabled reads).
INIT = """#!/bin/sh
echo "init.d/$(basename "$0") $*" >> "$OWRT_ROOT/calls.log"
case "$1" in
    enable) mkdir -p "$OWRT_ROOT/etc/rc.d"; touch "$OWRT_ROOT/etc/rc.d/$(basename "$0")" ;;
    disable) rm -f "$OWRT_ROOT/etc/rc.d/$(basename "$0")" ;;
    enabled) [ -e "$OWRT_ROOT/etc/rc.d/$(basename "$0")" ] ;;
esac
"""
# rc.common, for the init scripts the scripts write themselves (wrt-tunnel, ...).
RC_COMMON = """#!/bin/sh
script="$1"; shift
echo "init.d/$(basename "$script") $*" >> "$OWRT_ROOT/calls.log"
case "$1" in
    enable) mkdir -p "$OWRT_ROOT/etc/rc.d"; touch "$OWRT_ROOT/etc/rc.d/$(basename "$script")" ;;
    disable) rm -f "$OWRT_ROOT/etc/rc.d/$(basename "$script")" ;;
    enabled) [ -e "$OWRT_ROOT/etc/rc.d/$(basename "$script")" ] ;;
    start|stop) . "$script"; "$1" ;;
esac
"""


# A stand-in iptables: real rule lists per table and chain, in a JSON file, with -C (exit 1
# when absent), -I (to the top), -A (to the end) and -D (the first match, exit 1 when absent),
# so the order rules_up leaves, and what rules_down leaves behind, can be read back.
IPTABLES_FAKE = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ["IPT_STATE"]
db = json.load(open(state)) if os.path.exists(state) else {}
a = [x for x in sys.argv[1:] if x != "-w"]
table = "filter"
if a[:1] == ["-t"]:
    table, a = a[1], a[2:]
op, chain, rule = a[0], a[1], " ".join(a[2:])
rules = db.setdefault(table, {}).setdefault(chain, [])
if op == "-C":
    sys.exit(0 if rule in rules else 1)
if op == "-I":
    rules.insert(0, rule)
elif op == "-A":
    rules.append(rule)
elif op == "-D":
    if rule not in rules:
        sys.exit(1)
    rules.remove(rule)
json.dump(db, open(state, "w"))
'''


def rooted(text: str, root: Path) -> str:
    """The script with its absolute paths inside <root>, and a function for each fake:
    BusyBox sh runs its own applets (ip, ifup, ifdown, sleep ...) ahead of PATH, so a fake
    on PATH alone would be passed over (and BusyBox's ip read the real host's routes); a
    function comes before both."""
    # Each fake through this Python directly: not /usr/bin/env, one process start less a call.
    prelude = "".join(f'{f.name}() {{ "{sys.executable}" "{f}" "$@"; }}\n' for f in sorted(FAKES.iterdir())
                      if f.name != "fake")
    body = _ABS.sub(lambda m: f"{root}/{m.group(1)}/", text)
    if body.startswith("#!"):
        first, _, rest = body.partition("\n")
        return f"{first}\n{prelude}{rest}"
    return prelude + body


class Box:
    """One OpenWrt box: its uci state, the rest of its state, and what ran."""

    def __init__(self, tmp: Path):
        self.root = tmp / "box"
        for d in ("etc/init.d", "etc/config", "state/up", "uci", "tmp", "var/run", "usr/local/sbin"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        for name in ("travelmate", "firewall", "network", "rpcd", "wpad", "dnsmasq", "system"):
            self.write(f"etc/init.d/{name}", INIT, 0o755)
        self.write("etc/rc.common", RC_COMMON, 0o755)
        (self.root / "calls.log").write_text("")

    # --- state ---

    def write(self, rel: str, text: str, mode: int = 0o644) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(mode)
        return p

    def uci(self, *commands: str) -> None:
        """Run uci commands (as on the box), then commit: the box's settings before a test."""
        for c in commands:
            self._uci([*_split(c)])
        self._uci(["commit"])

    def _uci(self, argv: List[str], stdin: str = "") -> Tuple[int, str, str]:
        """The fake uci (fakes/uci), run in this process: the same code and files as the
        scripts' calls, without a new Python for each of the test's own (a process start is
        most of a call's time)."""
        mod = _uci_module()
        mod.ROOT, mod.D = str(self.root), str(self.root / "uci")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            was, sys.stdin = sys.stdin, io.StringIO(stdin)
            try:
                rc = mod.main(list(argv))
            finally:
                sys.stdin = was
        return rc, out.getvalue(), err.getvalue()

    def state(self, **files: str) -> None:
        """The fakes' answers: route="default via ... dev phy0-sta0", iwinfo=..., addr_<if>=...,
        l3_<network>=<its device> (l3_lan="br-lan")"""
        for k, v in files.items():
            if k.startswith("addr_"):
                self.write(f"state/addr/{k[5:]}", v)
            elif k.startswith("hs_"):
                self.write(f"state/hs/{k[3:]}", v)
            elif k.startswith("l3_"):
                self.write(f"state/l3/{k[3:]}", v)
            else:
                self.write(f"state/{k}", v)

    def up(self, *ifaces: str) -> None:
        for i in ifaces:
            self.write(f"state/up/{i}", "")

    def is_up(self, iface: str) -> bool:
        return (self.root / "state" / "up" / iface).exists()

    def get(self, ref: str) -> Optional[str]:
        """uci -q get <ref> on the box (None: not there)."""
        rc, out, _ = self._uci(["-q", "get", ref])
        return out.strip() if rc == 0 else None

    def show(self, pkg: str) -> str:
        return self._uci(["-q", "show", pkg])[1]

    def committed(self, pkg: str) -> list:
        p = self.root / "uci" / f"{pkg}.committed.json"
        return json.loads(p.read_text()) if p.exists() else []

    def calls(self) -> List[str]:
        return (self.root / "calls.log").read_text().splitlines()

    def file(self, rel: str) -> Optional[str]:
        p = self.root / rel
        return p.read_text() if p.exists() else None

    # --- running ---

    def env(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        e = {"PATH": f"{FAKES}:{os.environ.get('PATH', '/usr/bin:/bin')}", "OWRT_ROOT": str(self.root),
             "HOME": str(self.root), "LC_ALL": "C"}
        e.update(extra or {})
        return e

    def _run(self, argv: List[str], stdin: str = "", extra: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, env=self.env(extra), cwd=self.root,
                           timeout=60)
        return r.returncode, r.stdout, r.stderr

    def script(self, settings: Dict[str, str], *parts: Path) -> str:
        text = "".join(f"{k}={_q(v)}\n" for k, v in settings.items())
        for p in parts:
            text += p.read_text()
        return rooted(text, self.root)

    def router(self, step: str, *args: str, **settings: str) -> Tuple[int, str, str]:
        """router.sh <step> as wrt-ctl runs it: the settings (a sync's rules rendered as wrt-ctl
        renders them, unless given), openwrt-lib.sh, router.sh."""
        if step == "sync" and "UCI_BATCH" not in settings:
            import sys
            sys.path.insert(0, str(REPO))
            from wgt.wrt.rules import rules_batch
            settings["UCI_BATCH"] = rules_batch(str(OPENWRT))
        if step == "sync" and "TUNNEL_BATCH" not in settings:
            from wgt.wrt.rules import tunnel_batch
            settings["TUNNEL_BATCH"] = tunnel_batch(payload_tunnels(settings.get("TUNNELS", "")), str(OPENWRT))
        text = self.script(settings, OPENWRT / "openwrt-lib.sh", OPENWRT / "router.sh")
        return self._run([*SHELL, "-s", "--", step, *args], stdin=text)

    def install_helper(self) -> None:
        """The wrt helper, as sync installs it (/usr/local/sbin/wrt)."""
        import sys
        sys.path.insert(0, str(REPO))
        from wgt.wrt.core import helper_text
        self.write("usr/local/sbin/wrt", rooted(helper_text(str(OPENWRT)), self.root), 0o755)

    def wrt(self, *args: str) -> Tuple[int, str, str]:
        """The installed wrt helper (wrt status, use, killswitch ...), run with the box's shell."""
        return self._run([*SHELL, str(self.root / "usr/local/sbin/wrt"), *args])


_UCI = None


def _uci_module():
    """fakes/uci as a module, loaded once (it has no .py name)."""
    global _UCI
    if _UCI is None:
        os.environ.setdefault("OWRT_ROOT", "")      # read when it loads; each call sets its own root
        loader = importlib.machinery.SourceFileLoader("fake_uci", str(FAKES / "uci"))
        spec = importlib.util.spec_from_loader("fake_uci", loader)
        _UCI = importlib.util.module_from_spec(spec)
        loader.exec_module(_UCI)
    return _UCI


def payload_tunnels(payload: str) -> List[Tuple[str, str, str]]:
    """TUNNELS as router.sh's sync splits it: "@@@ <tunnel> <description>" lines, each followed
    by its config; (tunnel, description, config) for each, as wrt-ctl renders them from."""
    out: List[Tuple[str, str, str]] = []
    for line in payload.splitlines(True):
        m = re.match(r"@@@ (wg_[a-z0-9_]+)(?: (.*))?$", line.rstrip("\n"))
        if m:
            out.append((m.group(1), m.group(2) or "", ""))
        elif line.startswith("@@@ "):
            out.append(("", "", ""))                 # a name the box ignores: so are its lines
        elif out:
            out[-1] = (out[-1][0], out[-1][1], out[-1][2] + line)
    return [t for t in out if t[0]]


def _q(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


def _split(c: str) -> List[str]:
    import shlex
    return shlex.split(c)
