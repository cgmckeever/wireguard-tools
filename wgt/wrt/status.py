"""What wrt-ctl status prints: the helper's status lines as a table."""

from __future__ import annotations

from typing import Dict, List

from ..ctl import pucknet
from ..ctl.applctl import (
    ago,
    size,
    uplink_words,
)


def killswitch_words(keys: Dict[str, str]) -> str:
    """The kill switch as the page says it, from the helper's KILLSWITCH, _SET and _HELD."""
    ks = keys.get("KILLSWITCH", "?")
    held = keys.get("KILLSWITCH_HELD")
    if held == "split":                       # as the page: not used, a full tunnel's use turns it on
        return "not used (a split tunnel is in use; using a full one turns it on)"
    if held == "none":
        return "not used (no tunnels yet)"
    if ks == "off" and keys.get("KILLSWITCH_SET") == "on":
        return "off (set on: held off while there are no tunnels)"
    return ks

def status_text(text: str) -> str:
    """The helper's status lines as a table: each tunnel's state, handshake, path and traffic,
    then the one in use, the kill switch and the uplink. LuCI's page (luci/wrt.js) reads the
    same lines: keep the two in step (this is the source of truth)."""
    rows: List[List[str]] = []
    stats: Dict[str, List[str]] = {}
    paths: Dict[str, str] = {}
    splits: Dict[str, str] = {}
    keys: Dict[str, str] = {}
    for line in text.split("\n"):
        f = line.split(" ")
        if f[0] == "TUNNEL" and len(f) >= 5:
            rows.append(f[1:5])
        elif f[0] == "STATS" and len(f) >= 6:
            stats[f[1]] = f[2:6]
        elif f[0] == "PATH" and len(f) >= 3:
            paths[f[1]] = " ".join(f[2:]).replace(" -> ", " → ")
        elif f[0] == "SPLIT" and len(f) >= 3:
            splits[f[1]] = " ".join(f[2:])
        elif "=" in line:
            k, _, v = line.partition("=")
            keys[k] = v
    out_lines = [f"{'TUNNEL':<16} {'STATE':<7} {'HANDSHAKE':<11} {'TRAFFIC (rx/tx)':<17} PATH"]
    for name, split in splits.items():                # only these through it; the rest straight out
        paths[name] = f"{paths.get(name, name)} (split: {split})"
    for name, state, age, mark in rows:
        st = stats.get(name, ["0", "0", "-", "-"])
        traffic = f"{size(st[0])}/{size(st[1])}" if st[2] != "-" or st[0] != "0" else "-"
        label = (name + " *") if mark == "active" else name
        out_lines.append(f"{label:<16} {state:<7} {ago(age):<11} {traffic:<17} {paths.get(name, '')}")
    if not rows:
        out_lines.append("  none yet (wrt-ctl <router> add <server> makes a config, and its tunnel)")
    ks = killswitch_words(keys)
    if ks == "on" and rows and not any(state.strip("'") == "up" for _, state, _, _ in rows):
        ks = "on, and no tunnel up: the LAN has no internet until one starts"   # as the page says
    out_lines.append(f"in use: {keys.get('ACTIVE', 'none')} (*)   kill switch: {ks}   "
                     f"uplink: {uplink_words(keys.get('UPLINK', ''), keys.get('PORT', ''))}")
    up = [(name, age) for name, state, age, _ in rows if state.strip("'") == "up"]
    out_lines.append("tunnel up: " + (", ".join(f"{n} ({paths.get(n, '')}, handshake {ago(a)})" if paths.get(n)
                                                 else f"{n} (handshake {ago(a)})" for n, a in up) or "none"))
    out_lines.append("web page: " + WEB.get(keys.get("HTTPS", ""), WEB[""]))
    if "TRM_STATE" in keys:                       # LuCI's page says it the same way (wifiUplink)
        state, ssid = keys["TRM_STATE"], keys.get("TRM_SSID", "")
        out_lines.append("Wi-Fi uplink: " + (f"{ssid} ({state})" if ssid and state else state
                                             or "no status from Travelmate"))
    pn = pucknet.status_words(text)               # the page's pucknet row says the same
    if pn:
        out_lines.append("pucknet: " + pn)
    return "\n".join(out_lines)


# The helper's HTTPS= word (owrt_https_state), as status says it.
WEB = {
    "on": "HTTPS (plain HTTP is sent there)",
    "off": "plain HTTP only (https on turns HTTPS on)",
    "both": "HTTP and HTTPS, not forced (https on|off picks one)",
    "none": "none (no LuCI here)",
    "": "? (the router's wrt helper is older: sync updates it)",
}


