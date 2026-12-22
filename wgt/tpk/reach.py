"""Reaching the puck and the gateway: the puck the first way that answers
(SSH_LAN, then each gateway's link, then SSH_CLOUDFLARE), the gateway over ssh or
through wgt-ctl, and puck.sh streamed to the puck with its settings; on the gateway its own
`wgt gateway`."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import List, Optional, Tuple

from ..ctl import appliance, pucknet
from ..ctl import remote as ctl_remote
from ..ctl.applctl import SSH_KEEPALIVE, now_setting, step_failed, with_lib
from ..errors import WgtError
from .core import PROG, Stop, die, log, private_dir, q
from .session import Session

# The remote prefix that runs a command as root (sudo unless already root).
AS_ROOT = 'if [ "$(id -u)" = 0 ]; then S=; else S=sudo; fi; $S'
TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"     # as wgt's jump test uses (wgt/const.py)
EXIT_SCRIPT = "/usr/local/sbin/tunnel-puck-exit"
PORT_SCRIPT = "/usr/local/sbin/owrt-port"   # OpenWrt pucks: the box's port helper (wrt-ctl places the same)
GATEWAY_SCRIPT = "/usr/local/sbin/tunnel-puck-gateway"   # OpenWrt pucks: one gateway's link or clients off
# LuCI's tunnel-puck page (Services > tunnel-puck), on OpenWrt pucks with LuCI: scripts/<file>, where, mode.
LUCI_FILES = (
    ("luci/tunnel-puck-status", "/usr/local/sbin/tunnel-puck-status", "755"),
    ("luci/tunnel-puck.js", "/www/luci-static/resources/view/tunnel-puck.js", "644"),
    ("luci/menu.json", "/usr/share/luci/menu.d/luci-app-tunnel-puck.json", "644"),
    ("luci/acl.json", "/usr/share/rpcd/acl.d/luci-app-tunnel-puck.json", "644"),
)
TARGETS = ("debian", "openwrt")      # puck-<target>.sh
OPENWRT_SCRIPTS = ("appliances", "routers", "openwrt", "scripts")   # what anything on OpenWrt shares


def _devnull(flag: bool):
    return subprocess.DEVNULL if flag else None


class Reach(Session):
    """The session, with the ways to the puck and the gateway."""

    # --- one ssh, one probe ---

    def probe(self, args: List[str]) -> bool:
        r = subprocess.run(["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", *args, "true"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0

    def boot_id(self) -> str:
        """The puck's id for this boot, new at each one; "" if it doesn't answer."""
        r = subprocess.run([*self.puck_argv("-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"),
                            "cat /proc/sys/kernel/random/boot_id"],
                           text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return (r.stdout or "").strip() if r.returncode == 0 else ""

    def link_target(self, addr: str) -> str:
        return f"{self.puck_user}@{addr}" if self.puck_user else addr

    @property
    def known_hosts(self) -> str:
        """Through a link the puck's host key is kept under its name, in tunnel-puck's own
        known_hosts: link addresses get reused (a reflashed puck, a new puck on an old one's
        subnet). It's taken on first use, and link forgets it (WireGuard authenticates the link)."""
        return os.path.join(os.environ.get("HOME", ""), ".config", "tunnel-puck", "known_hosts")

    def alias_opts(self, alias: str) -> List[str]:
        # Its folder 0700 and the file 0600, whatever the umask: the keys of every puck reached.
        private_dir(os.path.dirname(self.known_hosts))
        if os.path.exists(self.known_hosts):
            os.chmod(self.known_hosts, 0o600)
        return ["-o", f"HostKeyAlias={alias}", "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "StrictHostKeyChecking=accept-new"]

    def link_opts(self, hop: str) -> List[str]:
        return [*self.alias_opts(f"tunnel-puck-{self.puck_name}"), "-J", hop]

    def pucknet_opts(self) -> List[str]:
        """Over pucknet (this computer on a box cabled to the puck): its key kept under its
        own alias, as a link's is, since the address is the slot's, not the box's."""
        return self.alias_opts(pucknet.ssh_alias(self.puck_name))

    def pucknet_target(self) -> str:
        """The puck's pucknet address, when it has a live slot; "" when not."""
        addr = pucknet.reach_address(self.puck_name)
        return self.link_target(addr) if addr else ""

    def forget_link_key(self) -> None:
        subprocess.run(["ssh-keygen", "-R", f"tunnel-puck-{self.puck_name}", "-f", self.known_hosts],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def cloudflared_bin(self) -> str:
        found = shutil.which("cloudflared")
        if not found:
            die("the emergency door needs cloudflared on this computer (macOS: brew install cloudflared; "
                "Linux: Cloudflare's package)")
        return found

    def cf_opts(self) -> List[str]:
        opts = ["-o", f"ProxyCommand={self.cloudflared_bin()} access ssh --hostname %h"]
        return opts + (["-o", f"User={self.puck_user}"] if self.puck_user else [])

    def route_opts(self) -> List[str]:
        if self.puck_route == "link":
            return self.link_opts(self.puck_hop)
        if self.puck_route == "cloudflare":
            return self.cf_opts()
        if self.puck_route == "pucknet":
            return self.pucknet_opts()
        return []

    def puck_argv(self, *ssh_flags: str) -> List[str]:
        return ["ssh", *ssh_flags, *SSH_KEEPALIVE, *self.route_opts(), self.puck]

    # --- which way to the puck ---

    def gateway_hop(self, gw: str) -> Optional[Tuple[str, str]]:
        """(the gateway's ssh target, the puck's link address) for a gateway the puck has a
        link to; None if it has none yet. Read aside, so the gateway loaded now stays."""
        with self.aside(quiet=True):
            try:
                self.load_gateway(gw, quiet=True)
            except Stop:
                return None
            return (self.g["GATEWAY_SSH"], self.ids["PUCK_LINK"]) if self.ids["PUCK_LINK"] else None

    def pick_puck(self, skip: str = "") -> None:
        """How to reach the puck, the first way that answers: SSH_LAN, each gateway's link
        (not <skip>'s: the one being taken down), pucknet, then Cloudflare. Once per run."""
        if self.puck:
            return
        self.require("SSH_LAN")
        lan, door = self.p["SSH_LAN"], self.p["SSH_CLOUDFLARE"]
        if self.dry:
            self.puck, self.puck_route, self.puck_via = lan, "lan", "SSH_LAN (dry run: not tried)"
        elif self.probe([lan]):
            self.puck, self.puck_route, self.puck_via = lan, "lan", "SSH_LAN"
        else:
            for gw in self.gateways():
                if gw == skip:
                    continue
                hop = self.gateway_hop(gw)
                if not hop:
                    continue
                via, target = hop[0], self.link_target(hop[1])
                if self.probe([*self.link_opts(via), target]):
                    self.puck, self.puck_route, self.puck_hop = target, "link", via
                    self.puck_gateway, self.puck_via = gw, f"the link to {gw}, through {via}"
                    break
            pn = "" if self.puck else self.pucknet_target()
            if pn and self.probe([*self.pucknet_opts(), pn]):
                self.puck, self.puck_route, self.puck_via = pn, "pucknet", "pucknet (a box it's cabled to)"
            if not self.puck and door:
                self.puck, self.puck_route = door, "cloudflare"
                self.puck_via = "SSH_CLOUDFLARE: Cloudflare, the emergency door (SSH_LAN and the links didn't answer)"
            elif not self.puck:
                others = ""
                if self.gateways():
                    taken = f" (not counting the one to {skip}, which this takes down)" if skip else ""
                    others = f", nor did its links{taken}"
                die(f"can't reach {self.puck_name}: SSH_LAN ({lan}) didn't answer{others}, "
                    "and there's no emergency door (SSH_CLOUDFLARE)")
        log(f"puck: {self.puck}, via {self.puck_via}")

    def route_around(self, gw: str) -> None:
        """Before taking down <gw>'s link: reach the puck another way if that's the one in use."""
        if self.puck_route != "link" or self.puck_gateway != gw:
            return
        log(f"the puck is reached through {gw}'s link, which this takes down: finding another way")
        self.puck = ""
        self.pick_puck(gw)

    # --- running things there ---

    def to(self, who: str, remote: str, *, stdin=None, capture=False, quiet_err=False, input_text=None,
           tty=False) -> subprocess.CompletedProcess:
        """<remote> on the puck or the gateway (the gateway through wgt-ctl, with wgt)."""
        self.last_step = f"a command on the {who}"
        if who == "puck":
            argv = self.puck_argv(*(["-t"] if tty else [])) + ([remote] if remote else [])
        elif self.g["WGT_SERVER"]:
            argv = [self.wgt_ctl, self.g["WGT_SERVER"], "ssh", remote]
        else:
            argv = ["ssh", *SSH_KEEPALIVE, self.g["GATEWAY_SSH"], remote]
        sys.stdout.flush()
        return subprocess.run(argv, stdin=stdin, input=input_text, text=True,
                              stdout=subprocess.PIPE if capture else None, stderr=_devnull(quiet_err))

    def gateway_checkout(self) -> str:
        """Where the gateway's wireguard-tools checkout would be: a wgt server's login line
        says (wgt-ctl's own reading of it), anything else the default, /opt/wireguard-tools."""
        name = self.g["WGT_SERVER"]
        if name:
            try:
                found = [s for s in ctl_remote.servers() if s.name == name]
            except WgtError:
                found = []
            if found:
                return found[0].dir
        return ctl_remote.DEF_DIR

    def run(self, who: str, script: str, *args: str, capture=False, quiet_err=False,
            quiet_out=False) -> Tuple[int, str]:
        """On the puck, puck.sh as root after its settings, ids.sh and its target's files; on the
        gateway, its checkout's `wgt gateway` as root with only the settings on stdin (<script> is
        "wgt gateway" there): (the exit code, its stdout when captured)."""
        joined = " ".join(args)
        if self.dry:
            where = self.puck if who == "puck" else self.g["GATEWAY_SSH"]
            if not quiet_err:
                log(f"[dry-run] on {where}: {script} {joined}")
            return 0, ""
        quoted = " ".join(q(a) for a in args)
        if who == "gateway":
            wgt = shlex.quote(f"{self.gateway_checkout()}/bin/wgt")
            r = self.to(who, f"{AS_ROOT} {wgt} gateway {quoted}", input_text=self.sent_vars(),
                        capture=capture or quiet_out, quiet_err=quiet_err)
            self.last_step = f"wgt gateway {args[0] if args else ''}".rstrip() + f" on the {who}"
            return r.returncode, (r.stdout or "") if capture else ""
        parts = [os.path.join(self.here, "ids.sh")]
        if who == "puck":
            target = self.puck_target()
            parts.append(os.path.join(self.here, "puck-lib.sh"))
            if target == "openwrt":          # what OpenWrt targets share, ahead of the puck's own
                parts.append(os.path.join(self.repo, *OPENWRT_SCRIPTS, "openwrt-lib.sh"))
            parts.append(os.path.join(self.here, f"puck-{target}.sh"))
        parts.append(os.path.join(self.here, script))
        text = self.sent_vars() + now_setting()
        for part in parts:
            with open(part, encoding="utf-8") as f:
                text += f.read()
        r = self.to(who, f"{AS_ROOT} sh -s -- {quoted}", input_text=text, capture=capture or quiet_out,
                    quiet_err=quiet_err)
        self.last_step = f"{script} {args[0] if args else ''}".rstrip() + f" on the {who}"
        return r.returncode, (r.stdout or "") if capture else ""

    def puck_target(self) -> str:
        """What the puck runs, for puck.sh's target file (puck-<target>.sh): asked once per run."""
        if not self.target:
            r = self.to("puck", "[ -f /etc/openwrt_release ] && echo openwrt || echo debian", capture=True,
                        stdin=subprocess.DEVNULL)
            said = (r.stdout or "").strip()
            if r.returncode or said not in TARGETS:
                # Never a guess: the wrong target's scripts (iptables on an nft router) do harm.
                die(f"couldn't ask {self.puck} what it runs (ssh said: {said or 'nothing'}, exit {r.returncode})")
            self.target = said
        return self.target

    def must(self, rc: int) -> None:
        """A step that failed ends the run with its code, saying which step (it said why)."""
        if rc:
            raise step_failed(rc, getattr(self, "last_step", ""))

    def wgt_gateway(self, *args: str, capture=False, quiet_err=False, stdin=None) -> Tuple[int, str]:
        """A wgt command on the gateway through wgt-ctl, which also delivers changed client
        configs to ~/wg-tunnels and keeps each device's fleet-wide number."""
        if self.dry:
            if not quiet_err:
                log(f"[dry-run] bin/wgt-ctl {self.g['WGT_SERVER']} {' '.join(args)}")
            return 0, ""
        sys.stdout.flush()
        r = subprocess.run([self.wgt_ctl, self.g["WGT_SERVER"], *args], stdin=stdin, text=True,
                           stdout=subprocess.PIPE if capture else None, stderr=_devnull(quiet_err))
        return r.returncode, r.stdout or ""

    def confirm_gateway(self, what: str) -> None:
        """Ask once per gateway before changing it (TPK_YES=1: yes)."""
        if self.dry or os.environ.get("TPK_YES") == "1" or self.confirmed:
            return
        from .core import ask_yes
        if not ask_yes(f"This changes the gateway {self.gw_name} ({self.g['GATEWAY_SSH']}: {what}). Continue?"):
            die(f"stopped; nothing more was changed on {self.gw_name}")
        self.confirmed = True

    def exit_script(self) -> str:
        """tunnel-puck-exit with the puck's own rules (exit-<target>.sh) at its @rules@ line."""
        with open(os.path.join(self.here, "tunnel-puck-exit"), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(self.here, f"exit-{self.puck_target()}.sh"), encoding="utf-8") as f:
            rules = f.read()
        return text.replace("# @rules@\n", rules, 1)

    def note_code(self, by: str) -> None:
        """The puck has all of tunnel-puck's code now (install_exit_script, then puck.sh's
        update or link): noted in its README.md. exit alone places only the scripts, so it
        doesn't say so."""
        if not self.dry:
            appliance.note_code(self.puck_name, "puck", f"{PROG} {by}", self.repo)

    def install_exit_script(self) -> None:
        """The exit's rules script, on the puck (every routing uses it)."""
        if self.dry:
            log(f"[dry-run] on {self.puck}: install tunnel-puck-exit")
            return
        new = f"{EXIT_SCRIPT}.new"       # written whole, then moved: no install(1) on OpenWrt
        place = (f"sh -c 'mkdir -p {os.path.dirname(EXIT_SCRIPT)} && cat > {new} && chmod 755 {new} "
                 f"&& mv -f {new} {EXIT_SCRIPT}'")
        self.must(self.to("puck", f"{AS_ROOT} {place}", input_text=self.exit_script()).returncode)
        if self.puck_target() == "openwrt":       # the port's helper, and LuCI's tunnel-puck page
            self.place(os.path.join(self.repo, *OPENWRT_SCRIPTS, "owrt-port"), PORT_SCRIPT, "755")
            self.place("tunnel-puck-gateway", GATEWAY_SCRIPT, "755")    # the service and hotplug ask it too
            for local, remote, mode in LUCI_FILES:
                self.place(local, remote, mode, luci=True)
            refresh = "rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache; /etc/init.d/rpcd reload"   # the menu, anew
            self.must(self.to("puck", f"{AS_ROOT} sh -c '[ -d /www/luci-static ] || exit 0; {refresh}'").returncode)

    def place(self, local: str, remote: str, mode: str, luci: bool = False) -> None:
        """scripts/<local> (or the file at that absolute path) on the puck as <remote>
        (written whole, then moved); luci: only where LuCI is installed."""
        if self.dry:
            log(f"[dry-run] on {self.puck}: install {remote}")
            return
        new = f"{remote}.new"
        only = "[ -d /www/luci-static ] || exit 0; " if luci else ""
        place = (f"sh -c '{only}mkdir -p {os.path.dirname(remote)} && cat > {new} && chmod {mode} {new} "
                 f"&& mv -f {new} {remote}'")
        with open(os.path.join(self.here, local), encoding="utf-8") as f:
            text = f.read()
        if local == "luci/tunnel-puck-status":      # openwrt-lib.sh's owrt_wifi_state, put in
            text = with_lib(text, os.path.join(self.repo, *OPENWRT_SCRIPTS), ("owrt_wifi_state",))
        self.must(self.to("puck", f"{AS_ROOT} {place}", input_text=text).returncode)
