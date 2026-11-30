"""`wgt gateway <pick|link|test|clients|undo>`: tunnel-puck's gateway side, the link a puck
dials (wgpk_<puck>) and, with TPK_ROUTING=tpk, the routing and kill switch for the clients
sent through it. tpk-ctl runs it over ssh; it was appliances/tunnel-puck/scripts/gateway.sh,
whose files (tests/golden/gateway/) and printed lines it keeps exactly.

Settings come on stdin, the KEY='value' lines tpk-ctl sends (session.SENT), never on the
command line: PUCK_PUBKEY is a key, and one day a private one may be sent too. Nothing here
logs a setting's value it didn't check first.

stdout is a step's result, which tpk-ctl parses: LINK=, PORT= (pick, link), PUBKEY= (link),
PASS/FAIL/INFO lines (test), CLIENT lines (clients). Logs and errors go to stderr, and every
command's own output is kept (Runner.run quiet), so nothing else reaches stdout.

ids.sh (a link's names and numbers: LINK_IF, KILL_NAME, TABLE, PRIO_ROUTE ...) is run with
sh, through tpk-ctl's own tpk.core.Ids, not ported: DEVELOPING.md makes it the one home of
those names, which the puck's scripts and tpk-ctl read from it too, and a Python copy would
be a second home a test could hold equal only over the inputs it tried. It reads nothing on
the system and changes nothing, so it runs directly rather than through the Runner.

It never changes WG_IF (the clients' interface) or wgt's own files; the link's files are
written with Files.put (beside, compared, renamed), not Files.write: they're not the
server's, so no change copies, and rollback leaves them alone."""

from __future__ import annotations

import glob
import os
import re
import shlex
import sys
import time
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, TextIO, Tuple

from . import store
from .const import REPO_DIR, Paths
from .errors import WgtError
from .system import Files, Out, Runner

if TYPE_CHECKING:
    from .ctx import Args

STEPS = ("pick", "link", "test", "clients", "undo")
USAGE = "wgt gateway pick|link|test|clients|undo  (settings on stdin: KEY='value' lines) | steps"
SCRIPTS = os.path.join(REPO_DIR, "appliances", "tunnel-puck", "scripts")
WGT = os.path.join(REPO_DIR, "bin", "wgt")     # this checkout's: test asks it for the jumps
FIRST_PORT = 51821
HANDSHAKE_FRESH = 180                          # seconds: test's "recent handshake"
LOOP_GUARD = 64                                # a rule check that never stops matching

# The settings read (gateway.sh's main), and the default of each that has one. An empty
# value takes the default too (as sh's ${X:=default}).
DEFAULTS = {"TPK_ROUTING": "tpk", "WG_IF": "wg0"}
READ = ("PUCK_NAME", "GATEWAY_NAME", "TPK_LINK", "PUCK_PORT", "TPK_LINK_AVOID", "PUCK_PUBKEY", "CLIENT_IPS",
        "CLIENT_IP6S", "WG_SUBNET", "JUMP_CODE", "JUMP_LAN_CODE", "JUMP_LANONLY_CODE", "TPK_DISABLED",
        *DEFAULTS)
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
IFNAME = re.compile(r"[A-Za-z0-9_.-]+")


def read_settings(text: str) -> Dict[str, str]:
    """NAME=value lines in sh's syntax (tpk-ctl quotes each value: applctl.q), blank lines
    and comments. Nothing is expanded. A line that isn't one assignment stops the run, its
    text not shown: it may hold a key."""
    out: Dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            words = []
        name, eq, value = words[0].partition("=") if len(words) == 1 else ("", "", "")
        if not eq or not NAME.fullmatch(name):
            raise WgtError(f"settings line {n} isn't NAME='value'")
        out[name] = value
    return out


def listed(addr: str, items: str) -> bool:
    """Is <addr> in the list, written with a /32 or /128 or not?"""
    return any((x.rsplit("/", 1)[0] if "/" in x else x) == addr for x in items.split())


def v4(addr: str) -> str:
    if not re.fullmatch(r"[0-9./]+", addr):
        raise WgtError(f"not an IPv4 address: '{addr}'")
    return addr


def v6(addr: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F:./]+", addr):
        raise WgtError(f"not an IPv6 address: '{addr}'")
    return addr


def awk_num(text: str) -> int:
    """A field as awk's `+ 0` reads it: its leading digits, else 0."""
    m = re.match(r"\s*([0-9]+)", text)
    return int(m.group(1)) if m else 0


def link_ids(puck: str, link: str, gateway: str) -> Dict[str, str]:
    """ids.sh's link_ids for this link (see the module's docstring for why it's asked, not ported)."""
    from .tpk.core import Ids, Stop
    try:
        return Ids(SCRIPTS).link_ids(puck, link, gateway)
    except Stop as e:
        raise WgtError(e.text) from None


class Gateway:
    """One step's run: the settings, the link's ids, and what changed."""

    def __init__(self, settings: Dict[str, str], runner: Runner, paths: Paths,
                 emit: Optional[Callable[[str], None]] = None, clock: Callable[[], float] = time.time):
        self.s = {k: settings.get(k, "") for k in READ}
        for k, d in DEFAULTS.items():
            self.s[k] = self.s[k] or d
        self.runner, self.paths, self.clock = runner, paths, clock
        self.files = Files(paths, runner)
        self.emit = emit or (lambda line: print(line, flush=True))
        self.changed = False       # a file put changed: the link restarts rather than starts
        self.failed = False        # test: a FAIL
        self.set_ids()
        if not IFNAME.fullmatch(self.s["WG_IF"]):
            raise WgtError("WG_IF must be an interface name")
        if self.s["TPK_ROUTING"] not in ("tpk", "wgt"):
            raise WgtError("TPK_ROUTING must be tpk or wgt")

    # --- names ---

    def set_ids(self) -> None:
        self.ids = link_ids(self.s["PUCK_NAME"], self.s["TPK_LINK"], self.s["GATEWAY_NAME"])

    def __getattr__(self, name: str) -> str:
        """An id (LINK_IF, TABLE ...) as an attribute, as gateway.sh had them as variables."""
        ids = self.__dict__.get("ids", {})
        if name in ids:
            return ids[name]
        raise AttributeError(name)

    @property
    def tpk(self) -> bool:
        return self.s["TPK_ROUTING"] == "tpk"

    @property
    def wg_if(self) -> str:
        return self.s["WG_IF"]

    @property
    def conf(self) -> str:
        return self.paths.wg(f"{self.LINK_IF}.conf")

    @property
    def key(self) -> str:
        return self.paths.wg(f"{self.LINK_IF}.key")

    @property
    def pub(self) -> str:
        return self.paths.wg(f"{self.LINK_IF}.pub")

    @property
    def kill(self) -> str:
        return os.path.join(self.paths.sbin_dir, self.KILL_NAME)

    @property
    def kill_unit(self) -> str:
        return os.path.join(self.paths.systemd_dir, f"{self.KILL_NAME}.service")

    @property
    def dropin(self) -> str:
        """With tpk routing the link starts after WG_IF and restarts with it: its PostUp puts
        routes "dev WG_IF" in its table, which a WG_IF restart drops."""
        return os.path.join(self.paths.systemd_dir, f"wg-quick@{self.LINK_IF}.service.d", "tunnel-puck.conf")

    # --- plumbing ---

    def log(self, msg: str) -> None:
        self.runner.out.log(msg)

    def run(self, *args: str) -> None:
        """A change that must work (gateway.sh's set -e)."""
        self.runner.run(list(args), quiet=True)

    def put(self, path: str, mode: int, text: str) -> None:
        if self.files.put(path, mode, text):
            self.changed = True
            self.log(f"wrote {path}")

    def lines(self, path: str) -> List[str]:
        return (store.read_text(path) or "").splitlines()

    def wg_confs(self) -> List[str]:
        return sorted(glob.glob(os.path.join(glob.escape(self.paths.wg_dir), "*.conf")))

    def port_busy(self, port: str) -> bool:
        return bool(self.runner.query(["ss", "-Hlun", f"sport = :{port}"]).strip())

    def ufw_active(self) -> bool:
        return any(x.startswith("Status: active") for x in self.runner.query(["ufw", "status"]).splitlines())

    def link_users(self, *addrs: str) -> str:
        """What else here has these addresses: an interface, or a WireGuard config (up or
        not). Never this puck's own link."""
        users = set()
        shown = self.runner.query(["ip", "-o", "-4", "addr", "show"]).splitlines()
        for a in addrs:
            for line in shown:
                f = line.split()
                if len(f) >= 4 and f[3].startswith(f"{a}/") and f[1] != self.LINK_IF:
                    users.add(f[1])
            for path in self.wg_confs():
                if path == self.conf:
                    continue
                if any(re.match(rf"Address *= *{re.escape(a)}/", x) for x in self.lines(path)):
                    users.add(os.path.basename(path)[:-len(".conf")])
        return " ".join(sorted(users))

    # --- pick ---

    def pick_link(self) -> None:
        """TPK_LINK, if empty: this link's own (if it exists), else the first /30 in
        10.99.0.0/24 nothing here uses that isn't in TPK_LINK_AVOID (the puck's links to
        other gateways: on the puck they must differ too)."""
        if self.s["TPK_LINK"]:
            return
        own = next((m.group(1) for m in (re.fullmatch(r"Address *= *10\.99\.0\.([0-9]+)/30", x)
                                         for x in self.lines(self.conf)) if m), "")
        if own:
            self.s["TPK_LINK"] = f"10.99.0.{int(own) - 1}/30"
        else:
            avoid = self.s["TPK_LINK_AVOID"].split()
            free = next((h for h in range(0, 253, 4) if f"10.99.0.{h}/30" not in avoid
                         and not self.link_users(f"10.99.0.{h + 1}", f"10.99.0.{h + 2}")), None)
            if free is None:
                raise WgtError("every /30 in 10.99.0.0/24 is in use here (or by the puck's other links)")
            self.s["TPK_LINK"] = f"10.99.0.{free}/30"
            self.log(f"picked TPK_LINK={self.s['TPK_LINK']}")
        self.set_ids()
        self.emit(f"LINK={self.s['TPK_LINK']}")

    def pick_port(self) -> None:
        """PUCK_PORT, if empty: this link's own, else the first UDP port from 51821 up that
        nothing listens on and no WireGuard config here names."""
        if self.s["PUCK_PORT"]:
            return
        port = next((m.group(1) for m in (re.match(r"ListenPort *= *(.*)", x) for x in self.lines(self.conf)) if m), "")
        if not port:
            n = FIRST_PORT
            while self.port_busy(str(n)) or any(re.fullmatch(rf"ListenPort *= *{n}", x)
                                                for path in self.wg_confs() for x in self.lines(path)):
                n += 1
                if n > 65535:
                    raise WgtError(f"no free UDP port from {FIRST_PORT} up")
            port = str(n)
            self.log(f"picked PUCK_PORT={port}")
        self.s["PUCK_PORT"] = port
        self.emit(f"PORT={port}")

    def step_pick(self) -> None:
        self.pick_link()
        self.pick_port()

    # --- link ---

    def preflight(self) -> None:
        if not self.runner.ok(["wg", "--version"]):
            raise WgtError("wg isn't installed (apt install wireguard-tools)")
        if self.tpk and not self.runner.ok(["ip", "link", "show", self.wg_if]):
            raise WgtError(f"no interface {self.wg_if} here: set WG_IF to the WireGuard interface "
                           "your clients connect to")
        other = self.link_users(self.GATEWAY_LINK, self.PUCK_LINK)
        if other:
            raise WgtError(f"{self.LINK_NET} is already used here, by {other}: "
                           "empty TPK_LINK and link picks a free one")
        port = self.s["PUCK_PORT"]
        if self.runner.query(["wg", "show", self.LINK_IF, "listen-port"]).strip() != port and self.port_busy(port):
            raise WgtError(f"UDP port {port} is already in use (ss -ulpn)")

    def keypair(self) -> str:
        """The link's public key, its private key made if there's none. In a dry run with
        none yet: "", as nothing would be kept."""
        priv = store.read_text(self.key) or ""
        if not priv:
            if self.runner.dry_run:
                self.runner.out.info(f"[dry-run] would make {self.key}")
                return ""
            priv = self.runner.query(["wg", "genkey"])
            if not priv.strip():
                raise WgtError("wg genkey made no key")
            self.files.put(self.key, 0o600, priv)
            self.log(f"made {self.key}")
        elif not self.runner.dry_run:
            os.chmod(self.key, 0o600)
        pub = self.runner.query(["wg", "pubkey"], input=priv).strip()
        if not pub:
            raise WgtError(f"wg pubkey couldn't read {self.key}")
        self.files.put(self.pub, 0o600, pub + "\n")
        return pub

    def wgt_conf(self) -> str:
        return f"""\
# tunnel-puck: the link the puck dials (written by gateway.sh link; not wgt's)
[Interface]
Address = {self.GATEWAY_LINK}/30
ListenPort = {self.s['PUCK_PORT']}
MTU = 1420
PostUp = wg set %i private-key {self.key}

[Peer]
# the puck
PublicKey = {self.s['PUCK_PUBKEY']}
AllowedIPs = {self.PUCK_LINK}/32
"""

    def wg_subnets(self) -> List[str]:
        """WG_SUBNET, else every IPv4 subnet WG_IF is on (its kernel routes), so traffic
        between clients stays on WG_IF."""
        nets = self.s["WG_SUBNET"].split()
        if not nets:
            shown = self.runner.query(["ip", "-4", "route", "show", "dev", self.wg_if, "proto", "kernel",
                                       "scope", "link"])
            nets = [line.split()[0] for line in shown.splitlines() if line.split()]
            if not nets:
                raise WgtError(f"WG_SUBNET is not set and {self.wg_if} has no IPv4 subnet to read")
        return [v4(n) for n in nets]

    def tpk_conf(self, nets: List[str]) -> str:
        """Route CLIENT_IPS through the puck, NAT onto the link, DNS to the puck. Every
        PostDown ends `|| true`: wg-quick runs its hooks under set -e, and one that fails (a
        rule already gone) would skip the rest."""
        wg, gw, pk, t, prio = self.wg_if, self.GATEWAY_LINK, self.PUCK_LINK, self.TABLE, self.PRIO_ROUTE
        routes = "".join(f"PostUp = ip route replace {n} dev {wg} table {t}\n" for n in nets)
        text = f"""\
# tunnel-puck: the link the puck dials, and the clients routed through it (written by gateway.sh link)
[Interface]
Address = {gw}/30
ListenPort = {self.s['PUCK_PORT']}
MTU = 1420
# Table = off: no routes from AllowedIPs; the rules below choose who uses the link
Table = off
PostUp = wg set %i private-key {self.key}
# Table {t}: the puck for everything, except the gateway's own clients, which stay on {wg}
{routes}PostUp = ip route replace default dev %i table {t}
PostDown = ip route flush table {t} || true
# Forward into the link and NAT onto it (the puck sees only {gw})
PostUp = iptables -I FORWARD -i {wg} -o %i -j ACCEPT
PostUp = iptables -I FORWARD -i %i -o {wg} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
PostUp = iptables -t nat -A POSTROUTING -o %i -j MASQUERADE
# The puck itself: its clients reach it only for DNS (redirected there, below) and ping.
# They're NATed onto {gw}, so on the puck they'd look like this gateway (whose
# ssh reaches it): this end is where they can be told apart. Inserted above the ACCEPT.
PostUp = iptables -I FORWARD -i {wg} -o %i -d {pk} -j DROP
PostUp = iptables -I FORWARD -i {wg} -o %i -d {pk} -p icmp --icmp-type echo-request -j ACCEPT
PostUp = iptables -I FORWARD -i {wg} -o %i -d {pk} -p tcp --dport 53 -j ACCEPT
PostUp = iptables -I FORWARD -i {wg} -o %i -d {pk} -p udp --dport 53 -j ACCEPT
PostDown = iptables -D FORWARD -i {wg} -o %i -d {pk} -p udp --dport 53 -j ACCEPT || true
PostDown = iptables -D FORWARD -i {wg} -o %i -d {pk} -p tcp --dport 53 -j ACCEPT || true
PostDown = iptables -D FORWARD -i {wg} -o %i -d {pk} -p icmp --icmp-type echo-request -j ACCEPT || true
PostDown = iptables -D FORWARD -i {wg} -o %i -d {pk} -j DROP || true
PostDown = iptables -D FORWARD -i {wg} -o %i -j ACCEPT || true
PostDown = iptables -D FORWARD -i %i -o {wg} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT || true
PostDown = iptables -t nat -D POSTROUTING -o %i -j MASQUERADE || true
"""
        # Disabled (tpk-ctl disable): no client is routed to the puck, so the kill switch
        # blocks them all; the link itself stays up.
        if self.disabled:
            text += (f"# disabled: CLIENT_IPS ({self.s['CLIENT_IPS']}) get no routing here, "
                     "so the kill switch blocks them\n")
        else:
            for ip in self.s["CLIENT_IPS"].split():
                rule = f"iif {wg} from {ip} lookup {t} priority {prio}"
                text += (f"# {ip}: through the puck, its DNS answered by the puck\n"
                         f"PostUp = ip rule del {rule} 2>/dev/null || true; ip rule add {rule}\n"
                         f"PostDown = ip rule del {rule} || true\n")
                for proto in ("udp", "tcp"):
                    dnat = f"PREROUTING -i {wg} -s {ip} -p {proto} --dport 53 -j DNAT --to-destination {pk}"
                    text += (f"PostUp = iptables -t nat -C {dnat} 2>/dev/null || iptables -t nat -I {dnat}\n"
                             f"PostDown = iptables -t nat -D {dnat} || true\n")
        return text + f"""
[Peer]
# the puck
PublicKey = {self.s['PUCK_PUBKEY']}
AllowedIPs = 0.0.0.0/0
"""

    @property
    def disabled(self) -> bool:
        return self.s["TPK_DISABLED"] == "yes"

    def kill_texts(self) -> Tuple[str, str]:
        """The kill switch, outside the link, so stopping it blocks these clients rather than
        letting them out through the gateway's own IP: its script and its unit. IPv6 by rule
        too (the link is IPv4 only): a FORWARD REJECT could end up below wgt's own ACCEPTs,
        which its wg0 PostUp puts back at the top."""
        up = down = ""
        for fam, ips in (("ip", self.s["CLIENT_IPS"]), ("ip -6", self.s["CLIENT_IP6S"])):
            for ip in ips.split():
                rule = f"iif {self.wg_if} from {ip} unreachable priority {self.PRIO_KILL}"
                up += f"{fam} rule del {rule} 2>/dev/null || true\n{fam} rule add {rule}\n"
                down += f"{fam} rule del {rule} 2>/dev/null || true\n"
        script = f"""\
#!/bin/sh
# {self.KILL_NAME} up|down (written by gateway.sh link, for the puck {self.s['PUCK_NAME']}): puck-exit clients never
# fall back to the gateway's own IP, and their IPv6 is blocked (the link is IPv4 only).
case "$1" in
up)
{up};;
down)
{down};;
esac
"""
        unit = f"""\
[Unit]
Description=tunnel-puck: puck-exit clients never fall back to the gateway's IP
After=network-online.target
Before=wg-quick@{self.wg_if}.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={self.kill} up
ExecStop={self.kill} down

[Install]
WantedBy=multi-user.target
"""
        return script, unit

    def step_link(self) -> None:
        if not self.s["PUCK_PUBKEY"]:
            raise WgtError("PUCK_PUBKEY is not set")
        self.pick_link()
        self.pick_port()
        if not self.s["PUCK_PORT"].isdigit():
            raise WgtError("PUCK_PORT must be a number")
        self.preflight()
        # Everything checked and rendered before the first write (gateway.sh wrote the
        # link's config, then stopped on a client that wasn't an address).
        if self.tpk:
            conf = self.tpk_conf(self.wg_subnets())
            for ip in self.s["CLIENT_IPS"].split():
                v4(ip)
            for ip in self.s["CLIENT_IP6S"].split():
                v6(ip)
            kill_script, kill_unit = self.kill_texts()
        else:
            conf = self.wgt_conf()
        pub = self.keypair()
        if pub:
            self.emit(f"PUBKEY={pub}")
        self.changed = False
        self.put(self.conf, 0o600, conf)
        if self.tpk:
            self.put(self.kill, 0o755, kill_script)
            self.put(self.kill_unit, 0o644, kill_unit)
            self.run("systemctl", "daemon-reload")
            self.run("systemctl", "enable", "-q", f"{self.KILL_NAME}.service")
            self.run("systemctl", "start", f"{self.KILL_NAME}.service")
            self.run(self.kill, "up")     # the new rules now (a restart left them all out meanwhile)
        self.open_port()
        self.tie_to_wg()
        unit = f"wg-quick@{self.LINK_IF}"
        self.run("systemctl", "enable", "-q", unit)
        self.run("systemctl", "restart" if self.changed else "start", unit)
        if self.tpk:
            self.prune(self.s["CLIENT_IPS"], self.s["CLIENT_IP6S"], self.disabled)
        self.log(f"{self.LINK_IF} up; it waits for the puck to dial in")

    def open_port(self) -> None:
        port = self.s["PUCK_PORT"]
        if self.ufw_active():
            self.run("ufw", "allow", f"{port}/udp")
            self.log(f"ufw: allowed {port}/udp")
        else:
            self.log(f"ufw isn't active here: make sure {port}/udp is open in this gateway's firewall "
                     "(and the provider's)")

    def tie_to_wg(self) -> None:
        if self.tpk:
            self.put(self.dropin, 0o644, f"[Unit]\nAfter=wg-quick@{self.wg_if}.service\n"
                                         f"PartOf=wg-quick@{self.wg_if}.service\n")
        else:
            self.drop_dropin()
        self.run("systemctl", "daemon-reload")

    def drop_dropin(self) -> None:
        self.files.remove(self.dropin)
        self.files.remove_empty_dir(os.path.dirname(self.dropin))

    def prune(self, clients: str, clients6: str, disabled: bool) -> None:
        """Remove the rules of clients no longer listed: a restart can't (it removes what the
        new files list, and they no longer list them). A rule's priority is this puck's own
        (ids.sh): another puck's are never touched. Disabled, no client keeps its routing or
        DNS through the puck (the kill switch's rules stay, and block them all)."""
        routed = "" if disabled else clients
        wg, r = self.wg_if, self.runner
        for prio, ip in self._rules(r.query(["ip", "rule", "show"]), (self.PRIO_ROUTE, self.PRIO_KILL)):
            if listed(ip, routed if prio == self.PRIO_ROUTE else clients):
                continue
            if r.attempt(["ip", "rule", "del", "priority", prio, "from", ip, "iif", wg]):
                self.log(f"removed rule {prio} for {ip}")
        for _, ip in self._rules(r.query(["ip", "-6", "rule", "show"]), (self.PRIO_KILL,)):
            if listed(ip[:-4] if ip.endswith("/128") else ip, clients6):
                continue
            if r.attempt(["ip", "-6", "rule", "del", "priority", self.PRIO_KILL, "from", ip, "iif", wg]):
                self.log(f"removed the IPv6 block for {ip}")
        to_puck = re.compile(rf"-i {re.escape(wg)} .*--to-destination {re.escape(self.PUCK_LINK)}$")
        for rule in r.query(["iptables", "-t", "nat", "-S", "PREROUTING"]).splitlines():
            if not to_puck.search(rule):
                continue
            m = re.match(r".* -s ([0-9.]*)/32 ", rule)
            ip = m.group(1) if m else ""
            if not ip or listed(ip, routed):
                continue
            words = rule.split()
            if words[:1] == ["-A"]:
                words[0] = "-D"
            if r.attempt(["iptables", "-t", "nat", *words]):
                self.log(f"removed the DNS redirect for {ip}")
        # An older gateway.sh blocked IPv6 with ip6tables REJECT rules, which nothing said
        # were this puck's: the ones for its own clients go (the rules above block them now).
        for ip in clients6.split():
            self._drop_all(["ip6tables"], ["FORWARD", "-i", wg, "-s", ip, "-j", "REJECT"])

    def _rules(self, shown: str, prios: Tuple[str, ...]) -> List[Tuple[str, str]]:
        """(priority, from) of each `ip rule show` line at one of <prios>, from WG_IF."""
        want = {f"{p}:" for p in prios if p}
        out = []
        for line in shown.splitlines():
            f = line.split()
            if len(f) >= 3 and f[0] in want and f[1] == "from" and any(
                    f[i] == "iif" and f[i + 1] == self.wg_if for i in range(2, len(f) - 1)):
                out.append((f[0][:-1], f[2]))
        return out

    def _drop_all(self, cmd: List[str], rule: List[str]) -> None:
        """Delete <rule> as long as it's there (it may be in more than once)."""
        for _ in range(LOOP_GUARD):
            if not self.runner.ok([*cmd, "-C", *rule]) or not self.runner.attempt([*cmd, "-D", *rule]):
                return

    # --- test ---

    def check(self, what: str, ok: bool) -> None:
        if ok:
            self.emit(f"PASS  {what}")
        else:
            self.emit(f"FAIL  {what}")
            self.failed = True

    def step_test(self) -> int:
        if not os.path.isfile(self.conf):
            self.check(f"{self.LINK_IF} isn't set up (tpk-ctl link)", False)
            return 1
        if not self.LINK_NET:
            self.check("TPK_LINK is empty in this puck's settings (tpk-ctl link fills it in)", False)
            return 1
        r, link = self.runner, self.LINK_IF
        self.check(f"{link} is up", r.ok(["ip", "link", "show", link]))
        shown = r.query(["wg", "show", link, "latest-handshakes"]).splitlines()
        t = awk_num((shown[0].split() + ["", ""])[1]) if shown else 0
        age = int(self.clock()) - t
        if t > 0 and age < HANDSHAKE_FRESH:
            self.check(f"{link} handshake {age}s ago", True)
        else:
            self.check(f"{link} has no recent handshake from the puck", False)
        self.check(f"the puck answers on the link (ping {self.PUCK_LINK})",
                   r.ok(["ping", "-c", "2", "-W", "2", self.PUCK_LINK]))
        if self.tpk:
            self.check("kill switch is on", r.ok(["systemctl", "is-active", "-q", f"{self.KILL_NAME}.service"]))
            self.check(f"table {self.TABLE} sends to the puck",
                       f"default dev {link}" in r.query(["ip", "route", "show", "table", self.TABLE]))
            if self.disabled:
                self.emit("INFO  disabled: CLIENT_IPS get no routing to the puck, "
                          "only the kill switch (tpk-ctl enable)")
            for ip in self.s["CLIENT_IPS"].split():
                rules = r.query(["ip", "rule", "show"])
                routed = re.search(rf"^{self.PRIO_ROUTE}:.*from {re.escape(ip)} .*lookup {self.TABLE}", rules, re.M)
                if self.disabled:
                    self.check(f"{ip}: not routed through the puck (disabled)", not routed)
                else:
                    self.check(f"{ip}: routed through the puck (rule {self.PRIO_ROUTE})", bool(routed))
                self.check(f"{ip}: kill switch (rule {self.PRIO_KILL})",
                           bool(re.search(rf"^{self.PRIO_KILL}:.*from {re.escape(ip)} .*unreachable", rules, re.M)))
        else:
            for code in (self.s["JUMP_CODE"] + " " + self.s["JUMP_LAN_CODE"] + " "
                         + self.s["JUMP_LANONLY_CODE"]).split():
                jumps = r.query([WGT, "jump", "list"])
                self.check(f"wgt has jump '{code}'", bool(re.search(rf"(?<!\w){re.escape(code)}(?!\w)", jumps)))
        return 1 if self.failed else 0

    # --- clients ---

    def step_clients(self) -> None:
        """Each of CLIENT_IPS's peer on WG_IF (the one whose AllowedIPs has it) and how long
        ago it last handshook: none, or missing (no such peer). Read-only, for status."""
        now = int(self.clock())
        peers = [line.split("\t") for line in self.runner.query(["wg", "show", self.wg_if, "dump"]).splitlines()[1:]]
        for ip in self.s["CLIENT_IPS"].split():
            found: Optional[List[str]] = None
            for f in peers:
                if len(f) > 3 and f"{ip}/32" in f[3].split(","):
                    found = f + [""] * 7
            if found is None:
                self.emit(f"CLIENT {ip} missing 0 0")
                continue
            hs = awk_num(found[4])
            self.emit(f"CLIENT {ip} {'none' if hs == 0 else now - hs} {awk_num(found[5])} {awk_num(found[6])}")

    # --- undo ---

    def step_undo(self) -> None:
        """Remove the link (and tpk routing's kill switch), and whatever a failed unit's
        PostDown, or a change of routing or link since, left behind. wgt jumps are removed
        with wgt itself first (the README's Undo)."""
        r, link, wg = self.runner, self.LINK_IF, self.wg_if
        r.attempt(["systemctl", "disable", "-q", "--now", f"wg-quick@{link}"])
        self.prune("", "", True)
        if self.TABLE:
            r.attempt(["ip", "route", "flush", "table", self.TABLE])
        for table, rule in (([], ["FORWARD", "-i", wg, "-o", link, "-j", "ACCEPT"]),
                            ([], ["FORWARD", "-i", link, "-o", wg, "-m", "conntrack", "--ctstate",
                                  "RELATED,ESTABLISHED", "-j", "ACCEPT"]),
                            (["-t", "nat"], ["POSTROUTING", "-o", link, "-j", "MASQUERADE"])):
            self._drop_all(["iptables", *table], rule)
        self.drop_dropin()
        if os.path.isfile(self.kill_unit):
            r.attempt(["systemctl", "disable", "-q", "--now", f"{self.KILL_NAME}.service"])
            self.files.remove(self.kill_unit, self.kill)
            self.run("systemctl", "daemon-reload")
        port = next((x[len("ListenPort = "):] for x in self.lines(self.conf) if x.startswith("ListenPort = ")), "")
        self.files.remove(self.conf, self.key, self.pub)
        if port and self.ufw_active():
            r.attempt(["ufw", "delete", "allow", f"{port}/udp"])
        self.log(f"{link} removed")

    def step(self, name: str) -> int:
        if name == "test":
            return self.step_test()
        {"pick": self.step_pick, "link": self.step_link, "clients": self.step_clients,
         "undo": self.step_undo}[name]()
        return 0


def run(args: Args, words: List[str], stdin: Optional[TextIO] = None, runner: Optional[Runner] = None,
        paths: Optional[Paths] = None, emit: Optional[Callable[[str], None]] = None,
        clock: Callable[[], float] = time.time) -> int:
    """`wgt gateway <step>`, from cli.main: no server state loaded (a gateway needn't be set
    up as a wgt server), stdout kept for the step's result. Tests pass the rest.
    `wgt gateway steps` lists the steps, and needs neither root nor settings: tpk-ctl asks it
    to tell a gateway whose wgt has this command from one it must stream gateway.sh to (an
    older wgt says "unknown command" and fails), so it changes and reads nothing."""
    if words == ["steps"]:
        (emit or (lambda line: print(line, flush=True)))(" ".join(STEPS))
        return 0
    if not words or words[0] not in STEPS:
        raise WgtError(f"usage: {USAGE}")
    if words[1:]:
        raise WgtError(f"unexpected: {' '.join(words[1:])} (usage: {USAGE})")
    if runner is None:
        if os.geteuid() != 0 and os.environ.get("WGT_SKIP_PREFLIGHT") != "1":
            raise WgtError("must run as root")
        runner = Runner(dry_run=args.dry_run, out=Out(stream=sys.stderr))
    stdin = stdin or sys.stdin
    if stdin.isatty():
        raise WgtError(f"the settings come on stdin, not a terminal ({USAGE})")
    settings = read_settings(stdin.read())
    return Gateway(settings, runner, paths or Paths(), emit, clock).step(words[0])

