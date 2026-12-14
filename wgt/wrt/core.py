"""wrt-ctl's ground floor: its names, the store's paths for a router, and the router's tunnels
as the store has them (their names, their keys' fingerprints, whether a config will do).
The pieces it shares with tpk-ctl are wgt/ctl/applctl.py's."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
from typing import Dict, List, Optional, Tuple

from ..ctl import home
from ..ctl.applctl import (
    Stop,
    die,
    shown,
    with_lib,
)
from ..errors import WgtError

PROG = "wrt-ctl"
COMMANDS = ["new", "config", "check", "init", "settings", "log", "sync", "add", "remove", "use", "killswitch", "status",
            "wifi", "ap", "port", "lan", "https", "pucknet", "ssh", "reboot", "undo"]
AS_ROOT = 'if [ "$(id -u)" = 0 ]; then S=; else S=sudo; fi; $S'
HELPER = "/usr/local/sbin/wrt"
PORT_HELPER = "/usr/local/sbin/owrt-port"      # the box's (scripts/owrt-port), tpk-ctl places the same
LUCI_FILES = (
    ("luci/wrt.js", "/www/luci-static/resources/view/wrt.js", "644"),
    ("luci/menu.json", "/usr/share/luci/menu.d/luci-app-wrt.json", "644"),
    ("luci/acl.json", "/usr/share/rpcd/acl.d/luci-app-wrt.json", "644"),
)
SENT = ["DEVICE", "WANT_WIFI", "WIFI_SSID", "WIFI_PSK", "WIFI_LIST", "WIFI_CAPTIVE", "WIFI_EXACT", "AP_LIST", "AP_SSID",
        "TUNNELS", "UCI_BATCH", "TUNNEL_BATCH", "BOX_HTTPS", "BOX_PROACTIVE", "BOX_WG_WATCHDOG", "BOX_LOG_KB"]
TEMPLATE = '''# wrt-ctl settings for one OpenWrt router: an OpenWrt router as a WireGuard client router.
# The folder's name is the router's device name in ~/wg-tunnels/devices/: its tunnels are
# that device's configs (wgt-ctl <server> client add <device> makes them; wrt-ctl add too).
SSH="root@{address}"           # how ssh reaches it: root, with your key

# The box's own settings, set at init and by wrt-ctl settings (left out: these defaults):
HTTPS="off"                    # the web page over HTTPS (on) or plain HTTP only (off: quicker on a small box)
TRAVELMATE_PROACTIVE="off"     # on: Travelmate keeps looking for a better network while connected
WG_WATCHDOG="5"                # minutes between runs of OpenWrt's WireGuard watchdog (1-60), or off
LOG_KB="128"                   # the log kept on flash across reboots, at most (16-4096 KB; never over a
                               # quarter of the free flash), or off: memory only
LOG_KEEP="10"                  # wrt-ctl log: how many fetched logs fleet/appliances/<router>/log/ keeps
                               # (1-100; this computer's, never sent to the box)
'''

# router.conf's own settings for the box: name -> (default, what it takes, the value sent or "").
BOX_DEFAULTS = {"HTTPS": "off", "TRAVELMATE_PROACTIVE": "off", "WG_WATCHDOG": "5", "LOG_KB": "128", "LOG_KEEP": "10"}


def box_settings(found: Dict[str, str], where: str) -> Dict[str, str]:
    """router.conf's settings for the box (BOX_DEFAULTS for any left out), checked; <where>
    names the file in a message."""
    got = {k: found.get(k, d).strip() for k, d in BOX_DEFAULTS.items()}

    def number(k: str, lo: int, hi: int, off: bool) -> None:
        v = got[k]
        if (off and v == "off") or (v.isdigit() and lo <= int(v) <= hi):
            got[k] = v if v == "off" else str(int(v))
            return
        die(f"{where}: {k} wants {lo}-{hi}{' or off' if off else ''} (got: {v})")

    for k in ("HTTPS", "TRAVELMATE_PROACTIVE"):
        if got[k] not in ("on", "off"):
            die(f"{where}: {k} wants on or off (got: {got[k]})")
    number("WG_WATCHDOG", 1, 60, True)
    number("LOG_KB", 16, 4096, True)
    number("LOG_KEEP", 1, 100, False)
    return got



# --- the store ---

def helper_text(scripts: str) -> str:
    """The wrt helper as it's installed: scripts/wrt, with openwrt-lib.sh's owrt_takes_default,
    owrt_https_state and owrt_wifi_state (those rules' one home) put in (applctl.with_lib)."""
    with open(os.path.join(scripts, "wrt"), encoding="utf-8") as f:
        return with_lib(f.read(), scripts, ("owrt_takes_default", "owrt_https_state", "owrt_wifi_state"))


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


HEADER = "# wireguard-tools client: "


def description(f: str) -> str:
    """What the router notes a tunnel as (its peer's description, after "wrt: "): the
    config's header line, else its file name. router.sh writes the same."""
    try:
        with open(f, encoding="utf-8") as c:
            for line in c:
                if line.startswith(HEADER):
                    return line[len(HEADER):].strip()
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
    # Every key first, then descriptions: a new config that took a renamed one's old name
    # (its description) never takes the tunnel the renamed one keeps by its key.
    for by_key in (True, False):
        for f in sorted(files):
            if f in named:
                continue
            if by_key:
                fp = fingerprint(f)
                name = (have or {}).get(f"fp:{fp}", "") if fp else ""
            else:
                name = (have or {}).get(description(f), "")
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
    for line in text.replace("\r", "").splitlines():     # as rules.val and router.sh's val read them
        m = re.match(r"([A-Za-z]+) *= *(.*)$", line)
        if m:
            got.setdefault(m.group(1), []).append(m.group(2).strip())
    one = lambda k: (got.get(k) or [""])[0]  # noqa: E731
    # What reaches uci: the settings, and the header line (the tunnel's description); a comment
    # like "# exit: this server's IP" never does.
    if any("'" in line for line in text.splitlines() if line.startswith(HEADER)
           or (line.strip() and not line.lstrip().startswith("#"))):
        return "a ' in a setting or its header line (the router's uci can't take that)"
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


