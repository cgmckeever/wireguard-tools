"""Config files, rendered as text: wg0.conf, warp.conf (and each jump's
wx-<code>.conf), px-<code>.conf, client configs and the templates. tests/golden pins the output:
a change to wg0.conf's settings restarts wg0 at the next setup."""

from __future__ import annotations

import os
import re
from typing import Callable, Iterator, List, Optional, Tuple

from . import rules
from .config import Config
from .const import JUMP_MTU, MARKER, TEMPLATE_DIR, jump_source_name
from .errors import WgtError
from .store import NO_PROVIDER, Exit, Snapshot, client_exit, name_warp

_KEY = re.compile(r"\s*=.*")
_VAL = re.compile(r"^[^=]*=\s*")
_COMMENT_OR_BLANK = re.compile(r"^\s*(#|$)")
_INTERFACE = re.compile(r"^\s*\[Interface\]")
_PEER = re.compile(r"^\s*\[Peer\]")


def render_template(name: str, **values: str) -> str:
    """templates/<name> with each {{KEY}} replaced; an unfilled {{KEY}} is an
    error. One pass: a value's own text (a jump's label) is never read as a
    {{KEY}}. Ends with exactly one newline."""
    path = os.path.join(TEMPLATE_DIR, name)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().rstrip("\n")
    except FileNotFoundError:
        raise WgtError(f"missing template: {path}") from None

    def fill(m: re.Match[str]) -> str:
        if m.group(1) not in values:
            raise WgtError(f"template {name}: no value for {m.group(0)}")
        return values[m.group(1)]
    out = re.sub(r"\{\{([A-Z0-9_]+)\}\}", fill, text)
    return out.rstrip("\n") + "\n"


def spaced(cidrs: str) -> str:
    """A comma list as configs write it, from how clients.db holds it: "a, b"."""
    return cidrs.replace(",", ", ")


def _address_text(cfg: Config, ip: str) -> str:
    """A client's addresses as configs write them: "ip/32, ip6/128"."""
    return spaced(cfg.client_addrs(ip))


def _kv(line: str) -> Tuple[str, str]:
    """(key, value) of a "Key = value" line."""
    k = _KEY.sub("", line, count=1).lstrip()
    v = _VAL.sub("", line, count=1).rstrip()
    return k, v


def _settings(conf: str) -> Iterator[Tuple[str, str, str]]:
    """What's in a WireGuard config, comments and blanks left out: (section, key, value),
    section being "i" or "p" ("" before the first). A section's header comes as a
    key of its own: "[Interface]" or "[Peer]"."""
    section = ""
    for line in conf.splitlines():
        if _INTERFACE.match(line):
            section = "i"
            yield section, "[Interface]", ""
        elif _PEER.match(line):
            section = "p"
            yield section, "[Peer]", ""
        elif not _COMMENT_OR_BLANK.match(line):
            yield (section, *_kv(line))


def check_jump_conf(text: str) -> None:
    """A jump's WireGuard config must have one interface key and IPv4 address
    and one peer with a key and endpoint."""
    for k in ("PrivateKey", "PublicKey", "Endpoint"):
        if sum(1 for line in text.splitlines() if re.match(rf"^\s*{k}\s*=", line)) != 1:
            raise WgtError(f"not a single-peer WireGuard config (need one {k})")
    if not re.search(r"^\s*Address\s*=.*[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", text, re.M):
        raise WgtError("the config has no IPv4 Address")


# --- wg0.conf ---

def render_wg_conf(cfg: Config, snap: Snapshot, pub_if: str, psk: Callable[[str], str]) -> str:
    """wg0.conf: interface, hook rules, and one [Peer] per enabled client (a
    disabled one leaves just a comment)."""
    p = cfg.paths
    addr = f"{cfg.server_ip}/{cfg.pfx}" + (f", {cfg.p6}::1/64" if cfg.ipv6 else "")
    if cfg.device_net:
        addr += f", {cfg.device_server_ip}/{cfg.device_net.split('/')[1]}"
    out: List[str] = [
        f"{MARKER}; peers are rebuilt from {p.client_db} (use wgt client)",
        "[Interface]",
        f"Address = {addr}",
        f"ListenPort = {cfg.WG_PORT}",
        f"MTU = {cfg.WG_MTU}",
    ]
    out += [f"PostUp = {line}" for line in rules.hook_cmds(cfg, snap, pub_if, up=True)]
    # Last: without the key no device can handshake, so none gets in before its rules exist.
    out.append(f"PostUp = wg set %i private-key {p.server_key}")
    out += [f"PostDown = {line}" for line in rules.hook_cmds(cfg, snap, pub_if, up=False)]
    text = "\n".join(out) + "\n"
    for c in snap.clients:
        if snap.is_disabled(c.name):
            text += f"\n# {c.name} ({c.ip}): disabled (wgt client enable {c.name})\n"
            continue
        text += f"\n[Peer]\n# {c.name}\nPublicKey = {c.pub}\n"
        key = psk(c.name)
        if key:
            text += f"PresharedKey = {key}\n"
        text += f"AllowedIPs = {_address_text(cfg, c.ip)}\n"
    return text


def wg_conf_address(text: str, name: str) -> str:
    """Config <name>'s IPv4 address as a wg0.conf from render_wg_conf lists it ("" if it
    doesn't): its peer's AllowedIPs, or its disabled line's."""
    m = re.search(rf"(?m)^# {re.escape(name)}\n(?:\w+ = .*\n)*?AllowedIPs = ([0-9.]+)/32", text) \
        or re.search(rf"(?m)^# {re.escape(name)} \(([0-9.]+)\): disabled", text)
    return m.group(1) if m else ""


# --- warp.conf and jumps' wx-<code>.conf ---

def profile_endpoint(profile: str) -> str:
    for line in profile.splitlines():
        if re.match(r"^\s*Endpoint\s*=", line):
            return _VAL.sub("", line, count=1)
    return ""


def render_warp_conf(cfg: Config, profile: str, has_ipv6: bool,
                     resolve4: Callable[[str], Optional[str]],
                     table: Optional[int] = None, mark: Optional[int] = None,
                     warn: Callable[[str], None] = lambda m: None) -> str:
    """A WARP tunnel config from a wgcf profile: Table = off, our MTU, no DNS,
    WARP's IPv6 address only when client IPv6 goes through it, keepalive,
    loose rp_filter (strict would drop WARP's replies) and the routing table's
    default route(s), which go when the tunnel goes down.

    For a jump's WARP give <table> and <mark>: its routes go to <table>,
    its packets carry <mark> (routed through the jump), and its endpoint is IPv4
    (the jump carries only IPv4 for it). Otherwise the endpoint is made IPv4 only
    on hosts without IPv6. A jump's that won't resolve is an error: kept as a name,
    wg-quick could resolve it to IPv6, which only the main table routes (the fwmark
    rule is IPv4), so that WARP would bypass the jump."""
    ep = profile_endpoint(profile)
    if (mark is not None or not has_ipv6) and ep:
        host, _, port = ep.rpartition(":")
        if not re.match(r"^[0-9.]+$", host):
            ip4 = resolve4(host)
            if ip4:
                ep = f"{ip4}:{port}"
            elif mark is not None:
                raise WgtError(f"could not resolve {host} to IPv4, which a jump's WARP needs (it reaches "
                               "WARP through the jump, IPv4 only); check DNS, then retry")
            else:
                warn(f"could not resolve {host} to IPv4; keeping it")
    if table is not None:
        routes = [f"{f} route replace default dev %i table {table}" for f in cfg.families()]
    else:
        routes = rules.warp_route(cfg)

    def addrs(key: str, value: str) -> Optional[str]:
        parts = [a for a in re.split(r"\s*,\s*", value) if a and (cfg.ipv6 or ":" not in a)]
        return f"{key} = {', '.join(parts)}" if parts else None

    out = [f"{MARKER} from wgcf-profile.conf; other routing/NAT is in wg0.conf"]
    for sec, k, v in _settings(profile):
        if k == "[Interface]":
            out += ["[Interface]", f"MTU = {cfg.WARP_MTU}", "Table = off"]
            if mark is not None:
                out.append(f"FwMark = {mark}")
            out.append("PostUp = sysctl -q -w net.ipv4.conf.%i.rp_filter=2")
            out += [f"PostUp = {r}" for r in routes]
            continue
        if k == "[Peer]":
            out += ["", "[Peer]"]
            continue
        if sec == "i" and (k in ("DNS", "MTU", "Table", "FwMark") or re.match(r"^(Pre|Post)(Up|Down)$", k)):
            continue
        if k in ("Address", "AllowedIPs"):
            a = addrs(k, v)
            if a:
                out.append(a)
            continue
        if k == "Endpoint":
            out.append(f"Endpoint = {ep}")
            continue
        if k == "PersistentKeepalive":
            continue
        out.append(f"{k} = {v}")
    out.append("PersistentKeepalive = 25")
    return "\n".join(out) + "\n"


# --- jumps' px-<code>.conf ---

def render_jump_conf(raw: str, e: Exit) -> str:
    """px-<code>.conf from an imported jump config: its key, IPv4 address and
    peer only; Table = off, our MTU, no DNS, loose rp_filter, and the exit's
    jump table's default route (the blackhole stays when the tunnel goes)."""
    out = [f"{MARKER} exit {e.code}: jump tunnel from exits/{jump_source_name(e.code)}; WARP inside it is {e.wx}"]
    for sec, k, v in _settings(raw):
        if k == "[Interface]":
            out += ["[Interface]", f"MTU = {JUMP_MTU}", "Table = off",
                    "PostUp = sysctl -q -w net.ipv4.conf.%i.rp_filter=2",
                    f"PostUp = ip route replace default dev %i table {rules.exit_ptable(e)}"]
        elif k == "[Peer]":
            out += ["", "[Peer]"]
        elif sec == "i" and k == "PrivateKey":
            out.append(f"{k} = {v}")
        elif sec == "i" and k == "Address":
            v4 = next((a for a in re.split(r"\s*,\s*", v) if "." in a), None)
            if v4:
                out.append(f"Address = {v4}")
        elif sec == "p" and k in ("PublicKey", "PresharedKey", "Endpoint"):
            out.append(f"{k} = {v}")
    out += ["AllowedIPs = 0.0.0.0/0", "PersistentKeepalive = 25"]
    return "\n".join(out) + "\n"


def peer_hint(raw: str) -> str:
    """The comment under [Peer] some providers write, e.g. Proton's "FR#252" ("" if none)."""
    in_peer = False
    for line in raw.splitlines():
        if _PEER.match(line):
            in_peer = True
        elif in_peer and re.match(r"^\s*#", line):
            return re.sub(r"^\s*#\s*", "", line)
    return ""


def detect_provider(raw: str) -> str:
    """Whose network a jump's config is, when the file says (NO_PROVIDER when it
    doesn't): Proton's "FR#252" under [Peer], nord.sh's "# source: nord" line."""
    if re.match(r"^[A-Z]{2}(-[A-Z]{2})?#[0-9]+\b", peer_hint(raw)):
        return "Proton"
    if re.search(r"(?m)^# source: nord\b", raw):
        return "Nord"
    return NO_PROVIDER


# --- client configs ---

def exit_desc(snap: Snapshot, name: str) -> str:
    """The "# exit:" line of a config: its exit and WARP, from its name."""
    code = client_exit(name)
    off = not name_warp(name)
    if code:
        e = snap.exit(code)
        routes = snap.exit_routes(code) if off else ()
        if routes:   # routes-only: the rest leaves from this server
            return f"{code} = {e.label if e else ''} (jump for {','.join(routes)} only, no WARP)"
        return f"{code} = {e.label if e else ''} (jump{', no WARP' if off else ' -> Cloudflare WARP'})"
    return "this server's IP (no WARP)" if off else "this server -> Cloudflare WARP"


def render_client_conf(cfg: Config, snap: Snapshot, name: str, ip: str, private_key: str,
                       server_pub: str, psk: str, endpoint: str, allowed: str) -> str:
    text = render_template(
        "client.conf.tmpl",
        NAME=name, SERVER_NAME=cfg.SERVER_NAME, EXIT=exit_desc(snap, name), PRIVATE_KEY=private_key,
        ADDRESS=_address_text(cfg, ip), DNS=cfg.WG_DNS, MTU=cfg.WG_MTU,
        SERVER_PUBLIC_KEY=server_pub, PRESHARED_KEY=psk, ENDPOINT=f"{endpoint}:{cfg.WG_PORT}",
        ALLOWED_IPS=spaced(allowed), DEVICE_NETWORK=cfg.device_net,
    )
    # No number, no device network: no line (an empty one would read as one to the sweep).
    return text if cfg.device_net else with_device_network(text, "")


# Existing configs are patched, not re-rendered: that would need each private key
# back out of its file, and any unrelated difference would mean re-sending every
# config to its device. These and templates/client.conf.tmpl must agree on the format.

def _set_line(pattern: str, line: str, text: str) -> str:
    """<line> in place of what <pattern> matches. A function, not a string: a label's
    or a DNS name's backslash isn't a regex escape."""
    return re.sub(pattern, lambda _: line, text)


def with_client_settings(cfg: Config, text: str, ip: str, allowed: str, endpoint: str) -> str:
    """A client config with the settings a device uses set to the current ones
    (<endpoint> with its port; AllowedIPs left alone if <allowed> is empty)."""
    want = {"Endpoint": endpoint, "Address": _address_text(cfg, ip), "DNS": cfg.WG_DNS, "MTU": cfg.WG_MTU}
    if allowed:
        want["AllowedIPs"] = spaced(allowed)
    for key, value in want.items():
        text = _set_line(rf"(?m)^{key} = .*$", f"{key} = {value}", text)
    return text


def with_client_header(cfg: Config, text: str, name: str) -> str:
    """A client config's "# wireguard-tools client:" line naming <name> and this
    server's current SERVER_NAME (wgt-ctl reads the server from it)."""
    return _set_line(r"(?m)^# wireguard-tools client: .*$", f"# wireguard-tools client: {name} on {cfg.SERVER_NAME}",
                     text)


def with_exit_line(snap: Snapshot, text: str, name: str) -> str:
    """A client config's "# exit:" line as its name and the jump's label say now."""
    return _set_line(r"(?m)^# exit: .*$", f"# exit: {exit_desc(snap, name)}", text)


def with_client_name(cfg: Config, snap: Snapshot, text: str, name: str) -> str:
    """A client config's comments for its new name (its way out is in the name)."""
    return with_exit_line(snap, with_client_header(cfg, text, name), name)


def with_first_line(text: str, prefix: str, line: str) -> str:
    """<text> with <line> first, and any earlier line starting with <prefix> dropped."""
    return line + "\n" + "".join(x + "\n" for x in text.splitlines() if not x.startswith(prefix))


def device_network_of(text: str) -> str:
    """A client config's "# device-network:" value ("" for none)."""
    m = re.search(r"(?m)^# device-network: *(.*?) *$", text)
    return m.group(1) if m else ""


def with_device_network(text: str, net: str) -> str:
    """The config with its "# device-network: <net>" header line (none for no <net>: a
    server with no number), added before [Interface] in configs written before the line
    existed, and without the "# server-address:" line it replaced. A comment, but a
    warped carrier routes it (wireguard-tunnels' sweep): a changed one is re-sent
    (server.sync_client_configs records it)."""
    text = re.sub(r"(?m)^# server-address:.*\n", "", text)
    if not net:
        return re.sub(r"(?m)^# device-network:.*\n", "", text)
    line = f"# device-network: {net}"
    if re.search(r"(?m)^# device-network:.*$", text):
        return _set_line(r"(?m)^# device-network:.*$", line, text)
    return re.sub(r"(?m)^\[Interface\]", line + "\n[Interface]", text, count=1)


# --- sysctl and the systemd drop-in ---

def accept_ra_key(pub_if: str) -> str:
    """Its sysctl name (a VLAN's dot would read as a separator: eth0/100)."""
    return f"net.ipv6.conf.{pub_if.replace('.', '/')}.accept_ra"


def sysctl_lines(cfg: Config, pub_if: str, has_ipv6: bool, accept_ra: Optional[str]) -> List[str]:
    """The forwarding sysctls. With IPv6 forwarding on, a host that gets its own
    IPv6 from router advertisements would stop accepting them (and lose its
    IPv6 route) unless accept_ra is 2."""
    out = ["net.ipv4.ip_forward = 1"]
    if not cfg.ipv6:
        return out
    # accept_ra first: turning forwarding on drops the routes learned from router
    # advertisements on any interface whose accept_ra isn't 2 yet.
    if has_ipv6 and accept_ra != "0":   # unreadable counts as "accepts"
        out.append(f"{accept_ra_key(pub_if)} = 2")
    out.append("net.ipv6.conf.all.forwarding = 1")
    return out


def render_sysctl(lines: List[str]) -> str:
    return "\n".join([MARKER] + lines) + "\n"


def render_logrotate(history_file: str, months: str) -> str:
    """logrotate's rule for the history: a new file each month, <months> old
    ones kept (compressed, all but the last), mode 600 (it names addresses). su:
    Ubuntu's /var/log is group-writable (root:syslog 775), and logrotate skips a
    file there unless told which user to rotate it as."""
    return (f"{MARKER}: the history of changes (wgt history), kept {months} months\n"
            f"{history_file} {{\n    su root root\n    monthly\n    rotate {months}\n    compress\n    delaycompress\n"
            "    missingok\n    notifempty\n    create 0600 root root\n}\n")


def render_dropin(cfg: Config) -> str:
    return render_template("wg-quick-after-warp.conf.tmpl", WG_IF=cfg.WG_IF, WARP_IF=cfg.WARP_IF)
