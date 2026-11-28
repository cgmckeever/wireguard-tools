"""wrt-ctl: an OpenWrt router's WireGuard routing, from your computer (bin/wrt-ctl).

A router is a device in the store: its tunnels are the configs in
devices/<device>/config/ (wgt-ctl delivers them and keeps them current), and its own
settings are fleet/appliances/<device>/router/router.conf (how to reach it), and its Wi-Fi
the box's fleet/appliances/<device>/wifi.conf (name::password lines). wrt-ctl streams
appliances/routers/openwrt/scripts/router.sh (after the shared openwrt-lib.sh) to it over ssh, and
installs the wrt helper and LuCI's WireGuard
Routing page there."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

from ..ctl import appliance, home
from ..errors import WgtError
from ..tpk.core import (
    OPEN_FLAG,
    Stop,
    ago,
    ask_yes,
    die,
    dry_run,
    have_tty,
    log,
    out,
    private_dir,
    q,
    read_list,
    read_settings,
    shown,
    size,
    wifi_list_or_stop,
    wifi_password,
    write_private,
)

PROG = "wrt-ctl"
COMMANDS = ["new", "config", "check", "init", "sync", "add", "remove", "use", "killswitch", "status", "wifi", "ap",
            "ssh", "reboot", "undo"]
AS_ROOT = 'if [ "$(id -u)" = 0 ]; then S=; else S=sudo; fi; $S'
HELPER = "/usr/local/sbin/wrt"
LUCI_FILES = (
    ("luci/wrt.js", "/www/luci-static/resources/view/wrt.js", "644"),
    ("luci/menu.json", "/usr/share/luci/menu.d/luci-app-wrt.json", "644"),
    ("luci/acl.json", "/usr/share/rpcd/acl.d/luci-app-wrt.json", "644"),
)
SENT = ["DEVICE", "WANT_WIFI", "WIFI_SSID", "WIFI_PSK", "WIFI_LIST", "AP_LIST", "AP_SSID", "TUNNELS"]
TEMPLATE = '''# wrt-ctl settings for one OpenWrt router: an OpenWrt router as a WireGuard client router.
# The folder's name is the router's device name in ~/wg-tunnels/devices/: its tunnels are
# that device's configs (wgt-ctl <server> client add <device> makes them; wrt-ctl add too).
SSH="root@{address}"           # how ssh reaches it: root, with your key
'''


def usage() -> str:
    return f"""{PROG} new <router> [<address>] [--wifi]   its settings, fleet/appliances/<router>/router/
{PROG} [<router>] config                  the settings, and the tunnels the device's configs make
{PROG} [<router>] check                   on the router, reads only: what's there, and what would clash
{PROG} [<router>] init                    the packages (WireGuard; Travelmate with a wifi.conf; LuCI's pages)
{PROG} [<router>] sync [{EMPTY_FLAG}]     the device's configs become its tunnels (wr_*); the wrt helper, services, page
                                          ({EMPTY_FLAG}: none left is meant: every tunnel goes, kill switch held off)
{PROG} [<router>] add <server> [<wgt client add options>]   a config for the router on <server> (wgt-ctl), then sync
{PROG} [<router>] remove <server> <config> [{EMPTY_FLAG}]   remove that config on <server> (wgt-ctl), then sync
{PROG} [<router>] use <tunnel>|none        the LAN goes out through that tunnel (the others down, and
                                          any other WireGuard interface taking the default route)
{PROG} [<router>] killswitch [on|off]      on: all traffic required through WireGuard
                                          off: traffic is not required through WireGuard
                                          (with no tunnels it's held off; on comes back with the first)
{PROG} [<router>] status                  the tunnels (path, traffic), the one in use, the kill switch, the uplink
{PROG} [<router>] wifi [list] | add <name> [--open] | remove <name>|all | sync   its Wi-Fi, through Travelmate
{PROG} [<router>] ap [list] | sync | use <name>   the Wi-Fi it broadcasts, from fleet/appliances/<router>/ap.conf
{PROG} [<router>] ssh [<command>]          a shell (or a command) on the router
{PROG} [<router>] reboot                  restart it
{PROG} [<router>] undo                    take wrt off it (tunnels, zone, services, page); the settings stay

WRT_ROUTER=<router> is the default with several; WRT_YES=1 answers yes; WRT_DRY_RUN=1 shows what would run.
configured routers: {' '.join(routers()) or 'none yet (wrt-ctl new <router>)'}"""


# --- the store ---

def store(fn, *args) -> str:
    try:
        return fn(*args)
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None


def routers() -> List[str]:
    """The configured routers: appliances with a router/router.conf."""
    try:
        return home.with_role("router")
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None


def clean(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def description(f: str) -> str:
    """What the router notes a tunnel as (its peer's description, after "wrt: "): the
    config's header line, else its file name. router.sh writes the same."""
    try:
        with open(f, encoding="utf-8") as c:
            for line in c:
                if line.startswith("# wireguard-tools client: "):
                    return line[len("# wireguard-tools client: "):].strip()
    except OSError:
        pass
    return os.path.basename(f)[:-len(".conf")]


def fingerprint(f: str) -> str:
    """A config's key fingerprint: the first 16 hex of its PrivateKey's SHA-256 (router.sh
    names gives the same for each tunnel). Never the key itself. "" when it has none."""
    try:
        with open(f, encoding="utf-8") as c:
            for line in c:
                k, eq, v = line.partition("=")
                if eq and k.strip() == "PrivateKey":
                    return hashlib.sha256(f"{v.strip()}\n".encode()).hexdigest()[:16]
    except OSError:
        pass
    return ""


def tunnel_names(files: List[str], device: str, have: Optional[Dict[str, str]] = None) -> List[Tuple[str, str]]:
    """(tunnel, file) for each config: wg_<server>[_wp][<the rest>], 15 characters at most
    (Linux's limit), as fruitsalad's were named: dengar.warp.chi-us -> wg_dengar_wpchi.
    have: the router's tunnels, "fp:<key fingerprint>" and description -> name; a config it
    already has keeps its tunnel's name, by its key first (a renamed config is the same
    tunnel, the one in use say), then by its description, so a new config never renames one."""
    taken: Dict[str, str] = {}
    named: Dict[str, str] = {}
    for f in sorted(files):
        fp = fingerprint(f)
        name = (have or {}).get(f"fp:{fp}", "") if fp else ""
        name = name or (have or {}).get(description(f), "")
        if name and name not in taken:
            taken[name], named[f] = f, name
    for name in set((have or {}).values()):  # a tunnel going away: its name isn't another's this time
        taken.setdefault(name, "")
    found = []
    for f in sorted(files):
        if f in named:
            found.append((named[f], f))
            continue
        base = os.path.basename(f)[:-len(".conf")]
        if base.endswith("." + device):
            base = base[:-len(device) - 1]
        words = base.split(".")
        server, rest = clean(words[0])[:6], words[1:]
        wp = "wp" if "warp" in rest else ""
        tail = clean("".join(w for w in rest if w != "warp"))
        name = f"wg_{server}" + (f"_{wp}{tail}" if wp or tail else "")
        if len(name) > 15:
            head = f"wg_{server}_{wp}"
            keep = 15 - len(head)
            name = head + (tail[:2] + tail[-3:] if keep >= 5 else tail[:keep])
        n, base_name = 2, name
        while name in taken:
            name = base_name[:15 - len(str(n))] + str(n)
            n += 1
        taken[name] = f
        found.append((name, f))
    return found


KEY_RE = re.compile(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]=")


def config_problem(text: str) -> str:
    """Why a config can't be a router's tunnel ("" when it can): checked before it's sent,
    so a bad one never replaces a working tunnel (router.sh checks the same, conf_problem)."""
    got: Dict[str, List[str]] = {}
    for line in text.splitlines():
        k, eq, v = line.partition("=")
        if eq and not line.lstrip().startswith("#"):
            got.setdefault(k.strip(), []).append(v.strip())
    one = lambda k: (got.get(k) or [""])[0]  # noqa: E731
    if "'" in text:
        return "a ' in it (the router's uci can't take that)"
    for k in ("PrivateKey", "PublicKey"):
        if not KEY_RE.fullmatch(one(k)):
            return f"no {k} (or not a WireGuard key)"
    if one("PresharedKey") and not KEY_RE.fullmatch(one("PresharedKey")):
        return "a PresharedKey that's not a key"
    for k in ("Address", "AllowedIPs"):
        nets = [n.strip() for v in got.get(k, []) for n in v.split(",") if n.strip()]
        if not nets:
            return f"no {k}"
        for n in nets:
            try:
                ipaddress.ip_network(n, strict=False)
            except ValueError:
                return f"{k} {n} isn't an address or network"
    host, _, port = one("Endpoint").rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        return "no Endpoint host:port (port 1-65535)"
    return ""


def device_configs(device: str) -> List[str]:
    """The configs a router's tunnels come from: devices/<device>/config/*.conf, without
    wireguard-tunnels' warped.* (those run inside their carrier, on its Mac). None there
    (no folder yet): []. A folder that's there but can't be read stops: it's never read
    as empty, which would take every tunnel off the router (cmd_sync)."""
    d = home.config_dir(device)
    if not os.path.isdir(d) and not os.path.lexists(d):
        return []
    try:
        names = os.listdir(d)
    except OSError as e:
        die(f"can't read {shown(d)} ({e.strerror}): nothing was changed")
    return sorted(os.path.join(d, n) for n in names if n.endswith(".conf") and not n.lower().startswith("warped."))


EMPTY_FLAG = "--allow-empty"


# --- one run ---

class Wrt:
    def __init__(self, repo: str):
        self.repo = repo
        self.scripts = os.path.join(repo, "appliances", "routers", "openwrt", "scripts")
        self.wgt_ctl = os.path.join(repo, "bin", "wgt-ctl")
        self.dry = dry_run()
        self.name = ""
        self.conf = ""
        self.ssh = ""
        self.extra: Dict[str, str] = dict.fromkeys(SENT, "")

    def load(self, name: str) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
            die(f"a router's name is its device name: a-z, 0-9 and -, starting with a letter (got: {name})")
        self.name, self.conf = name, os.path.join(store(home.router_dir, name), "router.conf")
        if not os.path.exists(self.conf):
            die(f"no router '{name}': {shown(self.conf)} doesn't exist (configured: {' '.join(routers())}; "
                f"{PROG} new {name} <address>)")
        log(f"router: {name} ({shown(self.conf)})")
        os.chmod(os.path.dirname(self.conf), 0o700)
        os.chmod(self.conf, 0o600)
        self.ssh = read_settings(self.conf).get("SSH", "")
        if not self.ssh or "<" in self.ssh:
            die(f"SSH in {shown(self.conf)} is empty or still the example")
        self.extra["DEVICE"] = name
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

    # --- reaching it ---

    def ssh_argv(self, *flags: str) -> List[str]:
        return ["ssh", *flags, self.ssh]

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
        text = "".join(f"{k}={q(v)}\n" for k, v in self.extra.items())
        for part in ("openwrt-lib.sh", "router.sh"):
            with open(os.path.join(self.scripts, part), encoding="utf-8") as f:
                text += f.read()
        r = self.to(f"{AS_ROOT} sh -s -- {step} {joined}", input_text=text, capture=capture)
        return r.returncode, r.stdout or ""

    def note_appliance(self) -> None:
        """What the box is, in its README.md's block (appliance.py): for people, never read."""
        if self.dry:
            return
        r = self.to("sh -s", input_text=appliance.PROBE, capture=True)
        found = appliance.parse(r.stdout or "")
        if r.returncode == 0 and found:
            log(f"noted in {shown(appliance.update_readme(self.name, found, 'wrt-ctl check'))}")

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
        if rc:
            raise Stop(rc)

    def place(self, local: str, remote: str, mode: str, luci: bool = False) -> None:
        """appliances/routers/openwrt/scripts/<local> on the router as <remote>, written whole then moved;
        luci: only where LuCI is installed."""
        if self.dry:
            log(f"[dry-run] on {self.ssh}: install {remote}")
            return
        new, only = f"{remote}.new", ("[ -d /www/luci-static ] || exit 0; " if luci else "")
        place = (f"sh -c '{only}mkdir -p {os.path.dirname(remote)} && cat > {new} && chmod {mode} {new} "
                 f"&& mv -f {new} {remote}'")
        with open(os.path.join(self.scripts, local), encoding="utf-8") as f:
            self.must(self.to(f"{AS_ROOT} {place}", input_text=f.read()).returncode)

    def install(self) -> None:
        """The wrt helper, and LuCI's WireGuard Routing page where LuCI is."""
        self.place("wrt", HELPER, "755")
        for local, remote, mode in LUCI_FILES:
            self.place(local, remote, mode, luci=True)
        if not self.dry:
            refresh = "rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache; /etc/init.d/rpcd reload"
            self.must(self.to(f"{AS_ROOT} sh -c '[ -d /www/luci-static ] || exit 0; {refresh}'").returncode)

    def wgt(self, server: str, *args: str) -> int:
        if self.dry:
            log(f"[dry-run] bin/wgt-ctl {server} {' '.join(args)}")
            return 0
        sys.stdout.flush()
        return subprocess.run([self.wgt_ctl, server, *args]).returncode

    # --- commands ---

    def cmd_config(self) -> None:
        """The names here are the ones a first sync gives; a router keeps the names it has."""
        out(f"router: {self.conf}")
        out(f"  {'SSH':<15} {self.ssh}")
        out(f"  {'wifi.conf':<15} {shown(self.wifi_file()) if self.extra['WANT_WIFI'] else '(none: ethernet only)'}")
        tunnels = self.tunnels()
        out(f"tunnels, from {shown(home.config_dir(self.name))}:")
        for name, f in tunnels:
            out(f"  {name:<16} {os.path.basename(f)}")
        if not tunnels:
            out(f"  none yet: {PROG} {self.name} add <server> (wgt-ctl makes a config for {self.name})")

    def cmd_sync(self, allow_empty: bool = False) -> None:
        have = self.router_tunnels()
        tunnels = self.tunnels(have)
        for _, f in tunnels:
            with open(f, encoding="utf-8") as c:
                text = c.read()
            if any(line.startswith("@@@ ") for line in text.splitlines()):
                die(f"{shown(f)} has a line starting '@@@ ', which wrt-ctl's message to the router uses")
            why = config_problem(text)
            if why:
                die(f"{shown(f)} won't do as a tunnel: {why}. Nothing was sent; the router's tunnels are as they were")
        if not tunnels and self.dry:
            die(f"no configs in {shown(home.config_dir(self.name))} (a real sync would take any tunnels the "
                "router has off it)")
        folder = home.config_dir(self.name)
        if not tunnels and have:
            # Every tunnel would go, and with none the kill switch is held off: the LAN goes
            # straight out the uplink. Only on purpose: a folder that's missing (WG_CONFIG_HOME
            # pointed elsewhere?) never; an empty one with --allow-empty (WRT_YES doesn't).
            them = ", ".join(sorted(set(have.values())))
            if not os.path.isdir(folder):
                die(f"{shown(folder)} doesn't exist (is WG_CONFIG_HOME right?), but {self.name} has tunnels ({them}): "
                    "nothing was changed. To take them all off, make that folder empty and sync "
                    f"{EMPTY_FLAG}")
            if not allow_empty:
                die(f"{shown(folder)} has no configs, but {self.name} has tunnels ({them}): a sync would take them "
                    "all off, and with none its kill switch is held off (the LAN goes straight out the uplink). "
                    f"Nothing was changed; if that's what you want: {PROG} {self.name} sync {EMPTY_FLAG}")
            log(f"WARN: taking every tunnel off {self.name} ({them}): its kill switch is held off until one is back, "
                 "so the LAN goes straight out the uplink")
        elif not tunnels:
            # The rest is put in place all the same (the helper, services, page and firewall,
            # the kill switch as it was: off on a new router), so a box has it from the start.
            log(f"no configs in {shown(home.config_dir(self.name))} yet: installing WireGuard Routing "
                f"without tunnels ({PROG} {self.name} add <server> makes one)")
        self.install()
        payload = []
        for name, f in tunnels:
            with open(f, encoding="utf-8") as c:
                payload.append(f"@@@ {name} {description(f)}\n{c.read().rstrip()}\n")
        self.extra["TUNNELS"] = "".join(payload)       # over ssh's stdin, never a command line
        self.must(self.run("sync")[0])
        self.extra["TUNNELS"] = ""

    def wifi_list_text(self) -> str:
        file = self.wifi_file()
        return read_list(file, f"no Wi-Fi list for {self.name}: {shown(file)}, one name::password per line")

    def cmd_ap(self, args: List[str]) -> None:
        """Its access points, from fleet/appliances/<name>/ap.conf (the same file tpk-ctl syncs)."""
        sub = args[0] if args else "list"
        if sub == "list" and len(args) <= 1:
            self.must(self.run("ap-list")[0])
        elif sub == "sync" and len(args) == 1:
            file = home.appliance_ap(self.name)
            self.extra["AP_LIST"] = read_list(file, f"no access point list for {self.name}: {shown(file)}, one "
                                              "name::password per line (the first is the one on)", bands=True)
            self.must(self.run("ap-sync")[0])
            self.extra["AP_LIST"] = ""
        elif sub == "use" and len(args) == 2:
            self.extra["AP_SSID"] = args[1]
            self.must(self.run("ap-use")[0])
        else:
            die(f"{PROG} ap [list] | sync | use <name>")

    def confirm_takeover(self) -> None:
        if self.dry:
            return
        others = [n for n in self.run("wifi-foreign", capture=True)[1].splitlines() if n]
        if not others or os.environ.get("WRT_YES") == "1" or os.environ.get("TPK_YES") == "1":
            return
        if not ask_yes(f"On {self.name}, Travelmate takes charge of the Wi-Fi: it switches {', '.join(others)} "
                       "on and off as it uses them (wifi remove all puts them as they were). Continue?"):
            die("stopped; the router's Wi-Fi is as it was")

    def cmd_wifi(self, args: List[str]) -> None:
        sub = args[0] if args else "list"
        if sub == "list":
            self.must(self.run("wifi-list")[0])
        elif sub == "sync":
            self.extra["WIFI_LIST"] = wifi_list_or_stop(self.wifi_list_text(), self.wifi_file(), PROG)
            self.confirm_takeover()
            self.must(self.run("wifi-sync")[0])
            self.extra["WIFI_LIST"] = ""
        elif sub == "add":
            names = [a for a in args[1:] if a != OPEN_FLAG]
            if len(names) != 1:
                die(f"{PROG} wifi add <network name> [{OPEN_FLAG}] (the password: asked for, or on stdin)")
            self.extra["WIFI_SSID"] = names[0]
            self.extra["WIFI_PSK"] = wifi_password(names[0], OPEN_FLAG in args)
            self.confirm_takeover()
            self.must(self.run("wifi-add")[0])
            self.extra["WIFI_PSK"] = ""
        elif sub == "remove":
            self.extra["WIFI_SSID"] = args[1] if len(args) > 1 else ""
            if not self.extra["WIFI_SSID"]:
                die(f"{PROG} wifi remove <network name>|all")
            self.must(self.run("wifi-remove")[0])
        else:
            die(f"{PROG} wifi [list] | add <name> [{OPEN_FLAG}] | remove <name>|all | sync")

    def cmd_add(self, args: List[str]) -> None:
        """A config for the router on a wgt server, through wgt-ctl (which delivers it to the
        device's folder), then the router's tunnels again."""
        if not args:
            die(f"{PROG} {self.name} add <server> [<wgt client add options>], e.g. --exit chi-us")
        server, rest = args[0], args[1:]
        yes = ["--yes"] if os.environ.get("WRT_YES") == "1" else []
        self.must(self.wgt(server, "client", "add", self.name, *rest, "--no-qr", *yes))
        self.cmd_sync()

    def cmd_remove(self, args: List[str]) -> None:
        allow_empty = EMPTY_FLAG in args
        args = [a for a in args if a != EMPTY_FLAG]
        if len(args) != 2:
            die(f"{PROG} {self.name} remove <server> <config> [{EMPTY_FLAG}] (the config's name on that server, "
                f"as wgt-ctl <server> client lists it)")
        server, config = args
        # Asked before the server changes: removing the last one would empty the router, and
        # a sync stopped after the server's removal would leave the router on a dead config.
        left = [f for f in device_configs(self.name) if os.path.basename(f) != f"{server}.{config}.conf"]
        if not left and not allow_empty and self.router_tunnels():
            die(f"{server} {config} is {self.name}'s last config: with no tunnels its kill switch is held off "
                f"(the LAN goes straight out the uplink). Nothing was changed; if that's what you want: "
                f"{PROG} {self.name} remove {server} {config} {EMPTY_FLAG}")
        yes = ["--yes"] if os.environ.get("WRT_YES") == "1" else []
        self.must(self.wgt(server, "client", "remove", config, *yes))
        self.cmd_sync(allow_empty)


def status_text(text: str) -> str:
    """The helper's status lines as a table: each tunnel's state, handshake, path and traffic,
    then the one in use, the kill switch and the uplink."""
    rows: List[List[str]] = []
    stats: Dict[str, List[str]] = {}
    paths: Dict[str, str] = {}
    keys: Dict[str, str] = {}
    for line in text.split("\n"):
        f = line.split(" ")
        if f[0] == "TUNNEL" and len(f) >= 5:
            rows.append(f[1:5])
        elif f[0] == "STATS" and len(f) >= 6:
            stats[f[1]] = f[2:6]
        elif f[0] == "PATH" and len(f) >= 3:
            paths[f[1]] = " ".join(f[2:]).replace(" -> ", " → ")
        elif "=" in line:
            k, _, v = line.partition("=")
            keys[k] = v
    out_lines = [f"{'TUNNEL':<16} {'STATE':<7} {'HANDSHAKE':<11} {'TRAFFIC (rx/tx)':<17} PATH"]
    for name, state, age, mark in rows:
        st = stats.get(name, ["0", "0", "-", "-"])
        traffic = f"{size(st[0])}/{size(st[1])}" if st[2] != "-" or st[0] != "0" else "-"
        label = (name + " *") if mark == "active" else name
        out_lines.append(f"{label:<16} {state:<7} {ago(age):<11} {traffic:<17} {paths.get(name, '')}")
    if not rows:
        out_lines.append("  none yet (wrt-ctl <router> add <server> makes a config, and its tunnel)")
    ks = keys.get("KILLSWITCH", "?")
    if ks == "off" and keys.get("KILLSWITCH_SET") == "on":
        ks = "off (set on: held off while there are no tunnels)"
    out_lines.append(f"in use: {keys.get('ACTIVE', 'none')} (*)   kill switch: {ks}   "
                     f"uplink: {keys.get('UPLINK') or 'none'}")
    return "\n".join(out_lines)


def cmd_new(args: List[str], repo: str) -> None:
    rest = [a for a in args if a != "--wifi"]
    if not rest:
        die(f"{PROG} new <router> [<address>] [--wifi] (the router's device name in ~/wg-tunnels/devices/)")
    name, address = rest[0], (rest[1] if len(rest) > 1 else "<address>")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
        die(f"a router's name is its device name: a-z, 0-9 and -, starting with a letter (got: {name})")
    if name in COMMANDS or name in ("help", "list"):
        die(f"'{name}' is one of {PROG}'s commands: name the router something else")
    d = store(home.router_dir, name)
    f = os.path.join(d, "router.conf")
    if os.path.exists(f):
        die(f"{shown(f)} already exists")
    if dry_run():
        log(f"[dry-run] would make {shown(f)}" + (" and its wifi.conf" if "--wifi" in args else ""))
        return
    try:
        home.make_dir(d)
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None
    write_private(f, TEMPLATE.format(address=address))
    log(f"made {shown(f)}" + (": fill in SSH" if address == "<address>" else ""))
    w = store(home.appliance_wifi, name)
    if "--wifi" in args and not os.path.exists(w):
        with open(home.wifi_example(repo), encoding="utf-8") as example:
            write_private(w, example.read())
        log(f"made {shown(w)}: one name::password per line, most preferred first")
    if not device_configs(name):
        log(f"no configs in {shown(home.config_dir(name))} yet: {PROG} {name} add <server> makes one")
    log(f"then: {PROG} {name} check, init, sync")


def dispatch(args: List[str], repo: str) -> int:
    first = args[0] if args else ""
    if first in ("", "-h", "--help", "help"):
        out(usage())
        return 0
    if first == "new":
        cmd_new(args[1:], repo)
        return 0
    w = Wrt(repo)
    if first not in COMMANDS:
        w_name, args = first, args[1:]
    else:
        names = routers()
        if len(names) != 1:
            default = os.environ.get("WRT_ROUTER", "")
            if default not in names:
                die(f"which router? {PROG} <router> {first}, or WRT_ROUTER=<router> (one of: {' '.join(names)})"
                    if names else f"no routers yet: {PROG} new <router> <address>")
            names = [default]
        w_name = names[0]
    w.load(w_name)
    cmd, rest = (args[0], args[1:]) if args else ("", [])
    if cmd == "config":
        w.cmd_config()
    elif cmd == "check":
        rc = w.run("check")[0]
        if rc == 255:
            log(f"couldn't reach {w.name} ({w.ssh})")
            return rc
        w.clock_check()
        w.note_appliance()
        log("nothing on the router clashes with wrt" if rc == 0 else "fix each CLASH above first")
        return rc
    elif cmd == "init":
        if w.extra["WANT_WIFI"]:          # with no uplink yet, init joins its first network by itself
            w.extra["WIFI_LIST"] = w.wifi_list_text()
        w.must(w.run("init")[0])
    elif cmd == "sync":
        if [a for a in rest if a != EMPTY_FLAG]:
            die(f"{PROG} {w.name} sync [{EMPTY_FLAG}]")
        w.cmd_sync(EMPTY_FLAG in rest)
    elif cmd == "add":
        w.cmd_add(rest)
    elif cmd == "remove":
        w.cmd_remove(rest)
    elif cmd == "use":
        if not rest:
            die(f"{PROG} use <tunnel>|none (wrt-ctl {w.name} status lists them)")
        w.must(w.run("use", rest[0])[0])
    elif cmd == "killswitch":
        w.must(w.run("killswitch", *rest[:1])[0])
    elif cmd == "status":
        rc, text = w.run("status", capture=True)
        out(status_text(text))
        w.must(rc)
    elif cmd == "wifi":
        w.cmd_wifi(rest)
    elif cmd == "ap":
        w.cmd_ap(rest)
    elif cmd == "ssh":
        if w.dry:
            log(f"[dry-run] ssh {w.ssh} {' '.join(rest)}")
            return 0
        flags = ["-t"] if sys.stdin.isatty() else []
        w.must(subprocess.run(w.ssh_argv(*flags) + rest).returncode)
    elif cmd == "reboot":
        if w.dry:
            log(f"[dry-run] on {w.ssh}: reboot")
            return 0
        w.to(f"{AS_ROOT} reboot")
        log(f"{w.name} is rebooting")
    elif cmd == "undo":
        if not w.dry and os.environ.get("WRT_YES") != "1" and not ask_yes(
                f"Take wrt off {w.name}: its tunnels, zone, kill switch, services and page?"):
            die("stopped; nothing was changed")
        w.must(w.run("undo")[0])
    else:
        out(usage())
        return 2
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(sys.argv[0])))
    try:
        for line in home.migrate_appliances(dry_run()):   # fleet/pucks/, fleet/openwrt/ -> fleet/appliances/, once
            log(line)
        return dispatch(sys.argv[1:] if argv is None else argv, repo)
    except Stop as e:
        sys.stdout.flush()
        if e.text:
            print(e.text.replace("tpk-ctl:", f"{PROG}:", 1), file=sys.stderr)
        return e.code
    except WgtError as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


__all__ = ["main", "tunnel_names", "have_tty", "private_dir"]
