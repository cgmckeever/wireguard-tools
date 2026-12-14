"""status: the puck and each gateway at a glance, read-only and quick (no jump is
brought up); --watch redraws it, --alert also rings when a config connects."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import List

from ..ctl import pucknet
from ..ctl.applctl import uplink_words
from .core import Stop, ago, die, lan_as, out, size
from .gateway_cmds import STATE_WORDS, GatewayCmds


def config_rows(head: str, rows: str, none: str) -> str:
    """status's rows under a gateway, with wgt client list's columns; <none> when empty."""
    if not rows:
        return none
    return f"  {head:<28} {'LAST HANDSHAKE':<14} {'RX':<7} TX\n{rows}"


def active_names(text: str) -> List[str]:
    """From status's lines, the configs (or tpk clients) in use: a last handshake under 3
    minutes (ago prints seconds under 2 minutes, then 2m)."""
    found = []
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 3 and re.fullmatch(r"[0-9]+s|2m", f[1]) and f[2] == "ago":
            found.append(f[0])
    return found


def notify(text: str) -> None:
    """A desktop notification, for status --alert: macOS (with a sound) or Linux; nothing elsewhere."""
    if shutil.which("osascript"):
        argv = ["osascript", "-e", "on run argv", "-e",
                'display notification (item 1 of argv) with title "tpk-ctl" sound name "Glass"', "-e", "end run", text]
    elif shutil.which("notify-send"):
        argv = ["notify-send", "tpk-ctl", text]
    else:
        return
    subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Status(GatewayCmds):
    """status, on top of the gateway commands."""

    def gateway_state(self) -> str:
        if self.g["TPK_DISABLED"] == "yes":
            return "disabled"
        return "partly" if self.g["TPK_DISABLED_CONFIGS"] else "serving"

    def client_lines(self, text: str) -> str:
        lines = []
        for line in text.splitlines():
            f = line.split(None, 4)
            if not f or f[0] != "CLIENT":
                continue
            ip, age, rx, tx = (f + ["", "", "", "", ""])[1:5]
            if age == "missing":
                lines.append(f"  {ip:<28} no peer on {self.g['WG_IF']} with this address")
            elif self.g["TPK_DISABLED"] == "yes":
                lines.append(f"  {ip:<28} {'disabled':<14} {size(rx):<7} {size(tx)}")
            else:
                lines.append(f"  {ip:<28} {ago(age):<14} {size(rx):<7} {size(tx)}")
        return "\n".join(lines)

    def cmd_status(self) -> None:
        self.reset_gateway()
        try:
            st = self.run("puck", "puck.sh", "status", capture=True, quiet_err=True)[1]
        except Stop as e:                 # the puck unreachable: the gateways' half still says a lot
            if e.text:
                print(e.text, file=sys.stderr)
            st = ""

        def get(key):
            return next((line[len(key) + 1:] for line in st.splitlines() if line.startswith(key + "=")), "")

        def hs(ifc):
            a = "\n".join(f[2] for f in (line.split() for line in st.splitlines())
                          if len(f) > 2 and f[0] == "HS" and f[1] == ifc)
            return ago(a or "missing")

        out(f"{self.puck_name}: via {self.puck_via}")
        lan, own_lan, wifi = get("LAN"), get("OWN_LAN"), get("WIFI")
        out(f"  uplink {uplink_words(get('UPLINK'))}{f' (LAN {lan})' if lan else ''}, public IP {get('IP')}, "
            f"saved Wi-Fi: {wifi or 'none'}")
        if get("DNS") in ("on", "off"):     # Puck DNS (tunnel-puck-exit dns; a Pi's is off)
            out(f"  Puck DNS: {get('DNS')}" + (": devices use the puck's DNS" if get("DNS") == "on"
                                                else ": devices use their own DNS (an OpenWrt puck: tpk-ctl dns on)"))
        pn = pucknet.status_words(st)               # the page's pucknet row says the same
        if pn:
            out(f"  pucknet: {pn}")
        names = self.the_gateways()
        if not names:
            out(f"  serves no gateway yet (tpk-ctl {self.puck_name} gateway add <gateway>)")
            return
        row = "{:<10} {:<11} {:<24} {:<25} {}"           # wgpk_<9 characters> 59m ago
        offs = {f[1]: f[2] for f in (line.split() for line in st.splitlines()) if len(f) == 3 and f[0] == "OFF"}
        out(row.format("GATEWAY", "STATE", "LINK", "RTUN", "JUMP"))
        for i, v in enumerate(names):
            if i:
                out()                     # a blank line between gateways
            self.load_gateway(v, quiet=True)
            g, ids = self.g, self.ids
            if not ids["LINK_NET"]:
                out(f"{v:<10} no link yet (tpk-ctl {self.puck_name}.{v} link)")
                continue
            link = f"{ids['PK_IF']} {hs(ids['PK_IF'])}"
            if g["TPK_ROUTING"] == "wgt":
                rtun = f"{ids['RTUN_IF']} {hs(ids['RTUN_IF'])}"
                # A read that failed says so (L1, review 1795931347): blank, it looks like "nothing there"
                state = ""
                jrc, jlist = self.wgt_gateway("jump", "list", capture=True, quiet_err=True)
                for line in jlist.splitlines():
                    f = line.split()
                    if f and f[0] == g["JUMP_CODE"]:
                        m = STATE_WORDS.search(line)
                        if m:
                            state = m.group(1) + (m.group(2) or "")
                            break
                jump = (f"{g['JUMP_CODE']} (unreadable: wgt-ctl exit {jrc})" if jrc
                        else f"{g['JUMP_CODE']} {state or f'(not on {v})'}")
                codes = f" {' '.join(self.jump_codes())} "
                rows = []
                crc, clist = self.wgt_gateway("client", "list", "--tsv", capture=True, quiet_err=True)
                for line in clist.splitlines():
                    f = line.split("\t")
                    f += [""] * (5 - len(f))
                    if f" {f[1]} " in codes:
                        t = f[4].split("/")
                        rows.append(f"  {f[0]:<28} {f[3]:<14} {t[0]:<7} {t[1] if len(t) > 1 else ''}")
                configs = (f"  couldn't read {v}'s configs (wgt-ctl exit {crc}): is {v} reachable?" if crc
                           else config_rows("CONFIG", "\n".join(rows), "  no configs on the jump yet "
                                            f"(tpk-ctl {self.puck_name}.{v} client <device>)"))
            else:
                rtun = jump = "-"
                grc, gout = self.run("gateway", "wgt gateway", "clients", capture=True, quiet_err=True)
                configs = (f"  couldn't read {v}'s clients (wgt gateway exit {grc}): is {v} reachable?" if grc
                           else config_rows("CLIENT", self.client_lines(gout),
                                            f"  clients (CLIENT_IPS): {g['CLIENT_IPS'] or 'none'}"))
            # Switched off on the puck's page: that says more than the gateway's side.
            state = {"link": "link off", "clients": "clients off"}.get(offs.get(v, ""), self.gateway_state())
            out(row.format(v, state, link, rtun, jump))
            if g["TPK_ROUTING"] == "wgt" and (g["JUMP_LAN_CODE"] or g["JUMP_LANONLY_CODE"]) and ids["LAN_MAP"]:
                seen = lan_as(lan, ids["LAN_MAP"])
                out(f"  its LAN through {v}: {ids['LAN_MAP']}" + (f" ({seen})" if seen else ""))
            if g["TPK_ROUTING"] == "wgt" and g["JUMP_PUCKLAN_CODE"] and ids["PUCK_MAP"]:
                seen = lan_as(own_lan, ids["PUCK_MAP"])
                out(f"  its own LAN through {v}: {ids['PUCK_MAP']}" + (f" ({seen})" if seen else ""))
            out(configs)

    def status_watch(self, bell: bool, args: List[str]) -> None:
        """status, redrawn every <seconds> (default 5) until Ctrl-C. bell (--alert): the
        terminal's bell when a config (or tpk client) comes on, with a line saying which."""
        every = args[0] if args else "5"
        if not re.fullmatch(r"[0-9]+", every) or int(every) == 0:
            die("status --watch|--alert [seconds]: a whole number of seconds")

        def leave(*_):   # SIGTERM: gone at once, the terminal's own screen back
            # To the terminal itself: during a round, sys.stdout is the round's buffer.
            os.write(1, b"\033[?1049l")
            os._exit(0)
        # Ctrl-C ends the watch, not the program: a menu that ran it comes back.
        was_int = signal.signal(signal.SIGINT, signal.default_int_handler)
        was_term = signal.signal(signal.SIGTERM, leave)
        sys.stdout.write("\033[?1049h")
        was: List[str] = []
        first, events = True, []  # type: bool, List[str]
        try:
            while True:
                import io
                buf, real = io.StringIO(), sys.stdout
                sys.stdout = buf
                err, sys.stderr = sys.stderr, buf
                try:
                    self.cmd_status()
                except Exception as e:                  # a round that fails still draws what it said
                    print(str(e), file=buf)
                finally:
                    sys.stdout, sys.stderr = real, err
                text, ring = buf.getvalue().rstrip("\n"), False
                if bell:
                    now = active_names(text)
                    if not first:
                        stamp = time.strftime("%H:%M:%S")
                        for n in now:
                            if n not in was:
                                ring = True
                                events.insert(0, f"{stamp} {n} connected")
                                notify(f"{n} connected ({self.puck_name})")
                        for n in was:
                            if n not in now:
                                events.insert(0, f"{stamp} {n} went idle")
                        events = events[:5]           # the newest five
                    was, first = now, False
                name = self.puck_name + (f".{self.gateway_pick}" if self.gateway_pick else "")
                shown_events = "\n".join(f"  {e}" for e in events)
                bell_on = ", bell on" if bell else ""
                sys.stdout.write(f"\033[H\033[2J{text}\n{shown_events}\n\033[2mtpk-ctl {name} status, "
                                 f"{time.strftime('%H:%M:%S')}: every {every}s{bell_on}  Ctrl-C quits"
                                 f"\033[0m\n{chr(7) if ring else ''}")
                sys.stdout.flush()
                time.sleep(int(every))
        except KeyboardInterrupt:   # Ctrl-C: back to whoever ran it (a menu comes back)
            pass
        finally:
            signal.signal(signal.SIGINT, was_int or signal.SIG_DFL)
            signal.signal(signal.SIGTERM, was_term or signal.SIG_DFL)
            sys.stdout.flush()
            os.write(1, b"\033[?1049l")
