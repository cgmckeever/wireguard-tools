"""One tpk-ctl run's state: the puck, the gateway loaded now, and how the puck is
reached; loading their settings files, and checking them (config)."""

from __future__ import annotations

import contextlib
import copy
import io
import os
import re
import sys
from typing import Dict, List

from .. import store as wgt_store
from ..ctl import home, remote
from ..errors import WgtError
from .core import (
    GATEWAY_VARS,
    ID_VARS,
    Ids,
    Stop,
    die,
    dry_run,
    gateway_file,
    gateways_of,
    have_tty,
    jump_code,
    lan_code,
    log,
    out,
    pick_one,
    placeholder,
    puck_file,
    pucks,
    q,
    read_settings,
    save_setting,
    server_of,
    short_default,
    short_name,
    shown,
    tty_line,
)

# The settings puck.sh and `wgt gateway` read: on the puck sent ahead of ids.sh and the script, on the
# gateway alone on stdin.
SENT = [
    "PUCK_NAME", "GATEWAY_NAME", "TPK_LINK", "TPK_LINK_AVOID", "GATEWAY_HOST", "PUCK_PORT", "TPK_ROUTING",
    "TPK_DISABLED",
    "WG_IF", "JUMP_CODE", "JUMP_LAN_CODE", "JUMP_LANONLY_CODE", "JUMP_PUCKLAN_MAP", "CLIENT_IPS", "CLIENT_IP6S",
    "WG_SUBNET",
    "SSH_CLOUDFLARE", "PUCK_PUBKEY", "GATEWAY_PUBKEY", "CF_TOKEN", "WIFI_SSID", "WIFI_PSK", "WIFI_LIST",
    "WIFI_CAPTIVE", "WIFI_EXACT", "AP_LIST", "AP_SSID",
    "PUCKNET_KEY", "PUCKNET_PSK", "PUCKNET_PEERS", "PUCKNET_PORT",
]


class Session:
    def __init__(self, repo: str, here: str):
        self.repo, self.here = repo, here
        self.examples = os.path.join(os.path.dirname(here), "examples")
        self.wgt_ctl = os.path.join(repo, "bin", "wgt-ctl")
        self.idsh = Ids(here)
        self.dry = dry_run()
        self.gateway_pick = ""
        self.puck_name = ""                       # the box's: its folder, and what tpk-ctl is told
        self.short = ""                           # the puck's on its links (PUCK_NAME)
        self.puck_conf = ""
        self.p: Dict[str, str] = {"SSH_LAN": "", "SSH_CLOUDFLARE": "", "CF_TOKEN_FILE": ""}
        self.puck_user = ""
        self.extra: Dict[str, str] = {}           # CF_TOKEN, WIFI_SSID, WIFI_PSK, WIFI_LIST when a step sends them
        # How the puck is reached: set once per run by pick_puck.
        self.puck = self.puck_route = self.puck_hop = self.puck_gateway = self.puck_via = ""
        self.target = ""                          # what the puck runs (reach.puck_target)
        self.reset_gateway_state()

    # --- state ---

    def reset_gateway_state(self) -> None:
        self.g: Dict[str, str] = dict.fromkeys(GATEWAY_VARS, "")
        self.gw_name, self.conf, self.confirmed = "", self.puck_conf, False
        self.link_avoid_v = self.puck_pubkey = self.gateway_pubkey = ""
        self.ids: Dict[str, str] = dict.fromkeys(ID_VARS, "")

    @contextlib.contextmanager
    def aside(self, quiet=False):
        """Run something that loads another gateway, then put this state back (the
        shell's subshell). quiet: its messages unseen."""
        saved = copy.copy(self.__dict__)
        saved = {k: (copy.copy(v) if isinstance(v, dict) else v) for k, v in saved.items()}
        err = sys.stderr
        if quiet:
            sys.stderr = io.StringIO()
        try:
            yield
        finally:
            sys.stderr = err
            self.__dict__.clear()
            self.__dict__.update(saved)

    def var(self, name: str) -> str:
        """A setting or value by its shell name (for vars, require and show_settings)."""
        if name == "PUCK_NAME":
            return self.short
        if name == "GATEWAY_NAME":
            return self.gw_name
        if name == "TPK_LINK_AVOID":
            return self.link_avoid_v
        if name == "PUCK_PUBKEY":
            return self.puck_pubkey
        if name == "GATEWAY_PUBKEY":
            return self.gateway_pubkey
        for table in (self.g, self.p, self.ids, self.extra):
            if name in table:
                return table[name]
        return ""

    def sent_vars(self) -> str:
        text = "".join(f"{s}={q(self.var(s))}\n" for s in SENT)
        renew = os.environ.get("TPK_RENEW", "")
        return text + (f"TPK_RENEW={q(renew)}\n" if renew else "")

    def link_ids(self) -> None:
        self.ids = self.idsh.link_ids(self.short, self.g["TPK_LINK"], self.gw_name, self.g["JUMP_PUCKLAN_MAP"])

    # --- settings ---

    def require(self, *names: str) -> None:
        """Each is set, and not still the example's value."""
        for s in names:
            f = self.puck_conf if s.startswith(("SSH_", "CF_")) else self.conf
            if placeholder(self.var(s)):
                die(f"{s} in {f} is empty or still the example")

    def save(self, key: str, value: str) -> None:
        save_setting(self.conf, key, value)

    def gateways(self) -> List[str]:
        return gateways_of(self.puck_name)

    def the_gateways(self) -> List[str]:
        return [self.gateway_pick] if self.gateway_pick else self.gateways()

    def load_puck(self) -> None:
        if not home.box_name_ok(self.puck_name):
            die(f"a box's name is up to 32 of a-z, 0-9 and -, starting with a letter (got: {self.puck_name})")
        self.puck_conf = puck_file(self.puck_name)
        if not os.access(self.puck_conf, os.R_OK):
            die(f"no puck '{self.puck_name}': {shown(self.puck_conf)} doesn't exist (configured: {' '.join(pucks())})")
        log(f"puck: {self.puck_name} ({shown(self.puck_conf)})")
        os.chmod(os.path.dirname(self.puck_conf), 0o700)
        os.chmod(self.puck_conf, 0o600)          # a hand-made copy too
        self.p = {"SSH_LAN": "", "SSH_CLOUDFLARE": "", "CF_TOKEN_FILE": ""}
        found = read_settings(self.puck_conf)
        self.p.update({k: found[k] for k in self.p if k in found})
        self.short = self.puck_short(found.get("PUCK_NAME", ""))
        lan = self.p["SSH_LAN"]
        self.puck_user = lan.split("@", 1)[0] if "@" in lan else ""
        self.reset_gateway()
        self.extra = {"CF_TOKEN": "", "WIFI_SSID": "", "WIFI_PSK": "", "WIFI_LIST": "", "WIFI_CAPTIVE": "",
                      "WIFI_EXACT": "", "AP_LIST": "", "AP_SSID": ""}

    def puck_short(self, saved: str, new: bool = False, save: bool = True) -> str:
        """The puck's name on its links: PUCK_NAME (saved), else the box's own when it fits a
        puck's name. A longer one is asked for once (Enter: the box's first 10 characters) and
        saved (unless not save: new saves it itself); with no terminal, new takes that default,
        and anything else stops."""
        box, short = self.puck_name, saved
        if not short and len(box) <= 10:
            short = box
        if not short:
            default = short_default(box)
            if have_tty():
                print(f"'{box}' is longer than a puck's name can be (10 characters: it names the puck's "
                      "interfaces). The puck's name on its links, saved as PUCK_NAME:", file=sys.stderr)
                short = tty_line(f"[Enter for {default}]: ") or default
            elif new:
                short = default
            else:
                die(f"'{box}' is longer than a puck's name can be: set PUCK_NAME in {shown(self.puck_conf)} "
                    f"(up to 10 of a-z, 0-9 and -, e.g. PUCK_NAME=\"{default}\")")
        self.idsh.puck_name_ok(short)
        for p in pucks():
            if p != box and short_name(p) == short:
                die(f"puck '{p}' goes by '{short}' on its links too, and a gateway tells its pucks apart by it: "
                    f"set PUCK_NAME in {shown(self.puck_conf)} to another")
        if short != saved and save:
            if short == box:
                pass                              # the box's own name: nothing to save
            elif self.dry:
                log(f"[dry-run] would save PUCK_NAME=\"{short}\" in {shown(self.puck_conf)}")
            else:
                save_setting(self.puck_conf, "PUCK_NAME", short)
        return short

    def reset_gateway(self) -> None:
        """No gateway loaded: its settings empty, saves go to the puck's file."""
        self.reset_gateway_state()
        self.link_ids()

    def load_gateway(self, gw: str, quiet: bool = False) -> None:
        """Read the gateway's settings file, and fill in what follows from it. quiet: no
        log line, and no questions (stops instead)."""
        self.idsh.gateway_name_ok(gw)
        self.reset_gateway()
        self.gw_name, self.conf = gw, gateway_file(self.puck_name, gw)
        if not os.access(self.conf, os.R_OK):
            die(f"{self.puck_name} serves no gateway '{gw}': {shown(self.conf)} doesn't exist (its gateways: "
                f"{' '.join(self.gateways())}; add one: tpk-ctl {self.puck_name} gateway add {gw})")
        if not quiet:
            log(f"gateway: {gw} ({shown(self.conf)})")
        os.chmod(os.path.dirname(self.conf), 0o700)
        os.chmod(self.conf, 0o600)
        found = read_settings(self.conf)
        g = self.g
        g.update({k: found[k] for k in GATEWAY_VARS if k in found})
        g["TPK_ROUTING"] = g["TPK_ROUTING"] or "tpk"
        g["WG_IF"] = g["WG_IF"] or "wg0"
        g["JUMP_CODE"] = jump_code(g["JUMP_CODE"], self.short)
        g["JUMP_LABEL"] = g["JUMP_LABEL"] or self.short
        g["JUMP_LAN_CODE"] = lan_code(g["JUMP_LAN_CODE"], g["JUMP_LAN"], g["JUMP_CODE"], "a")
        if g["JUMP_LAN_CODE"]:
            g["JUMP_LAN_LABEL"] = g["JUMP_LAN_LABEL"] or f"{g['JUMP_LABEL']}, egress + LAN"
        g["JUMP_LANONLY_CODE"] = lan_code(g["JUMP_LANONLY_CODE"], g["JUMP_LANONLY"], g["JUMP_CODE"], "l")
        if g["JUMP_LANONLY_CODE"]:
            g["JUMP_LANONLY_LABEL"] = g["JUMP_LANONLY_LABEL"] or f"{g['JUMP_LABEL']}, LAN only"
        g["JUMP_PUCKLAN_CODE"] = lan_code(g["JUMP_PUCKLAN_CODE"], g["JUMP_PUCKLAN"], g["JUMP_CODE"], "p")
        if g["JUMP_PUCKLAN_CODE"]:
            g["JUMP_PUCKLAN_LABEL"] = g["JUMP_PUCKLAN_LABEL"] or f"{g['JUMP_LABEL']}, puck's LAN"
        self.link_ids()
        if g["TPK_ROUTING"] == "wgt":
            self.wgt_gateway_settings(quiet)
        elif g["TPK_ROUTING"] == "tpk":
            if g["WGT_SERVER"]:
                die("WGT_SERVER is for TPK_ROUTING=wgt; with tpk, empty it and set GATEWAY_SSH and GATEWAY_HOST")
        else:
            die(f"TPK_ROUTING must be tpk or wgt (in {self.conf})")

    def wgt_servers(self) -> List[str]:
        """wgt-ctl's servers (WgtError when the list can't be read)."""
        return [s.name for s in remote.servers()]

    def wgt_gateway_settings(self, quiet: bool) -> None:
        """TPK_ROUTING=wgt drives the gateway through wgt-ctl: the gateway is WGT_SERVER (empty:
        the gateway's own name, if wgt-ctl lists it, else asked for), and GATEWAY_SSH (and
        GATEWAY_HOST, unless set) come from wgt-ctl's list."""
        g = self.g
        if not os.access(self.wgt_ctl, os.X_OK):
            die(f"TPK_ROUTING=wgt needs wgt-ctl at {self.wgt_ctl} (tunnel-puck inside a wireguard-tools checkout)")
        if not g["WGT_SERVER"]:
            try:
                listed = self.gw_name in self.wgt_servers()
            except WgtError:
                listed = False
            if listed:
                g["WGT_SERVER"] = self.gw_name
            elif quiet:
                die(f"WGT_SERVER is empty in {self.conf}")
            else:
                self.choose_wgt_server()
        try:
            g["GATEWAY_SSH"] = remote.find(g["WGT_SERVER"]).target
        except WgtError:
            die(f"WGT_SERVER '{g['WGT_SERVER']}' isn't in wgt-ctl's list (see: bin/wgt-ctl list)")
        if placeholder(g["GATEWAY_HOST"]):
            g["GATEWAY_HOST"] = g["GATEWAY_SSH"].split("@", 1)[-1]

    def choose_wgt_server(self) -> None:
        """WGT_SERVER, when it's empty: a server from wgt-ctl's list, or a new one added
        with wgt-ctl init. Saved in the gateway's settings file. Needs a terminal."""
        if not have_tty():
            die(f"TPK_ROUTING=wgt goes through wgt-ctl: set WGT_SERVER in {self.conf} to the gateway's name in "
                "bin/wgt-ctl list (not there yet? bin/wgt-ctl init adds it)")
        try:
            before = self.wgt_servers()
        except WgtError:
            die("can't read wgt-ctl's server list (bin/wgt-ctl list says why)")
        print(f"TPK_ROUTING=wgt: which wgt server is {self.gw_name} (for {self.puck_name})?", file=sys.stderr)
        for i, n in enumerate(before, 1):
            print(f"  {i}) {n}", file=sys.stderr)
        print("  a) add a new one: bin/wgt-ctl init sets up wgt on it (or adopts one already running it)",
              file=sys.stderr)
        answer = tty_line("[number or a]: " if before else "[a]: ")
        if not answer and not before:
            answer = "a"
        if answer in ("a", "A"):
            if self.dry:
                die("a dry run doesn't add a server: run it without TPK_DRY_RUN, or set WGT_SERVER")
            from .core import ask_yes
            if not ask_yes("wgt-ctl init connects to that server and sets it up (or adopts it). Continue?"):
                die("stopped; nothing was changed")
            import subprocess
            with open("/dev/tty") as t:
                if subprocess.run([self.wgt_ctl, "init"], stdin=t).returncode:
                    die("wgt-ctl init didn't finish: nothing was saved")
            new = [s for s in self.wgt_servers() if s not in before]
            if not new:
                die("wgt-ctl init added no server: set WGT_SERVER by hand")
            self.g["WGT_SERVER"] = new[0]
        elif not re.fullmatch(r"[0-9]+", answer):
            die("no server chosen")
        else:
            number = int(answer)
            if not 0 < number <= len(before):
                die(f"no server {answer}")
            self.g["WGT_SERVER"] = before[number - 1]
        if self.dry:
            log(f'[dry-run] would save WGT_SERVER="{self.g["WGT_SERVER"]}"')
        else:
            self.save("WGT_SERVER", self.g["WGT_SERVER"])

    def ask_puck(self, command: str) -> str:
        names = pucks()
        if not names:
            die("no settings yet: bin/tpk-ctl new, then fill it in")
        return pick_one("puck", names, os.environ.get("TPK_PUCK", ""),
                      f"which puck? tpk-ctl <puck> {command}, or TPK_PUCK=<puck>")

    def one_gateway(self, command: str) -> None:
        """Load the gateway a command works on: the one named, else the puck's only one, else ask."""
        if self.gateway_pick:
            self.load_gateway(self.gateway_pick)
            return
        names = self.gateways()
        if not names:
            die(f"{self.puck_name} serves no gateway yet: tpk-ctl {self.puck_name} gateway add <gateway>")
        self.load_gateway(pick_one("gateway", names, os.environ.get("TPK_GATEWAY", ""),
                                 f"which gateway? tpk-ctl {self.puck_name}.<gateway> {command}, "
                                 "or TPK_GATEWAY=<gateway>"))

    # --- the loaded gateway's jumps ---

    def jump_codes(self) -> List[str]:
        return [c for c in (self.g["JUMP_CODE"], self.g["JUMP_LAN_CODE"], self.g["JUMP_LANONLY_CODE"],
                            self.g["JUMP_PUCKLAN_CODE"]) if c]

    def rtun_ifs(self) -> str:
        ifs = [self.ids["RTUN_IF"]]
        if self.g["JUMP_LAN_CODE"]:
            ifs.append(self.ids["RTUN_LAN_IF"])
        if self.g["JUMP_LANONLY_CODE"]:
            ifs.append(self.ids["RTUN_LO_IF"])
        if self.g["JUMP_PUCKLAN_CODE"]:
            ifs.append(self.ids["RTUN_PL_IF"])
        return " ".join(ifs)

    # --- checking the settings ---

    def show_settings(self, *names: str) -> None:
        for s in names:
            out(f"  {s:<15} {self.var(s) or '(empty)'}")

    def gateway_config(self, show: bool = True) -> None:
        """The loaded gateway's settings, shown (unless not show) and checked."""
        g = self.g
        if show:
            out(f"gateway {self.gw_name}: {self.conf}")
            self.show_settings(*GATEWAY_VARS)
            if self.ids["LINK_NET"]:
                ifs = self.ids["PK_IF"] + (f" {self.rtun_ifs()}" if g["TPK_ROUTING"] == "wgt" else "")
                out(f"  {'(on the puck)':<15} {ifs}")
        self.require("GATEWAY_SSH", "GATEWAY_HOST")
        if g["PUCK_PORT"] and not re.fullmatch(r"[0-9]+", g["PUCK_PORT"]):
            die("PUCK_PORT must be a number, or empty (link picks one)")
        if g["TPK_ROUTING"] == "wgt":
            for code in self.jump_codes():      # wgt's own rule for a new jump's code
                if not wgt_store.new_exit_code(code):
                    die(f"jump code '{code}' won't do: {wgt_store.EXIT_CODE_RULE}. "
                        "Set JUMP_CODE (or JUMP_LAN_CODE, JUMP_LANONLY_CODE, JUMP_PUCKLAN_CODE) yourself")
        elif not g["CLIENT_IPS"]:
            log(f"note: CLIENT_IPS is empty, so no client goes through the puck on {self.gw_name} yet (README 2.2)")
        self.check_others()

    def theirs(self, path: str, gw: str) -> Dict[str, str]:
        """Another gateway file's settings, as check_others compares them."""
        found = dict.fromkeys(GATEWAY_VARS, "")
        found["TPK_ROUTING"] = "tpk"
        found.update({k: v for k, v in read_settings(path).items() if k in found})
        if found["TPK_ROUTING"] == "wgt" and not found["WGT_SERVER"]:
            found["WGT_SERVER"] = gw
        return found

    def check_others(self) -> None:
        """Refuse what clashes with the loaded gateway's settings. The same puck: not the same
        gateway twice, and never the same TPK_LINK (its interfaces are named from it). Another
        puck on the same gateway: not its TPK_LINK or PUCK_PORT, and by routing not a jump
        code (wgt) or a client address (tpk). The gateway checks again when link runs."""
        g = self.g
        me = server_of(g["TPK_ROUTING"], g["WGT_SERVER"], g["GATEWAY_SSH"])
        for p in pucks():
            for o in gateways_of(p):
                f = gateway_file(p, o)
                if f == self.conf:
                    continue
                t = self.theirs(f, o)
                them = server_of(t["TPK_ROUTING"], t["WGT_SERVER"], t["GATEWAY_SSH"])
                if p == self.puck_name:
                    if them == me:
                        die(f"{shown(f)} is the same gateway as {shown(self.conf)}: one settings file per gateway")
                    if g["TPK_LINK"] and t["TPK_LINK"] == g["TPK_LINK"]:
                        die(f"{p}'s link to {o} also has TPK_LINK {g['TPK_LINK']}, and on the puck they must "
                            f"differ: empty it in {self.conf}, and link picks another")
                    continue
                if them != me:
                    continue
                if g["TPK_LINK"] and t["TPK_LINK"] == g["TPK_LINK"]:
                    die(f"puck '{p}' on the same gateway also has TPK_LINK {g['TPK_LINK']}: empty it, and link "
                        "picks a free one")
                if g["PUCK_PORT"] and t["PUCK_PORT"] == g["PUCK_PORT"]:
                    die(f"puck '{p}' on the same gateway also uses PUCK_PORT {g['PUCK_PORT']}: empty it, and link "
                        "picks a free one")
                if g["JUMP_PUCKLAN_MAP"] and t.get("JUMP_PUCKLAN_MAP") == g["JUMP_PUCKLAN_MAP"]:
                    die(f"puck '{p}' on the same gateway also uses JUMP_PUCKLAN_MAP {g['JUMP_PUCKLAN_MAP']}: "
                        "each puck's own LAN needs a /24 of its own there")
                if t["TPK_ROUTING"] != g["TPK_ROUTING"]:
                    continue
                if g["TPK_ROUTING"] == "wgt":
                    mine = self.jump_codes()
                    fix = "set JUMP_CODE, JUMP_LAN_CODE, JUMP_LANONLY_CODE or JUMP_PUCKLAN_CODE"
                    ocode = jump_code(t["JUMP_CODE"], short_name(p))
                    other = [c for c in (ocode, lan_code(t["JUMP_LAN_CODE"], t["JUMP_LAN"], ocode, "a"),
                                         lan_code(t["JUMP_LANONLY_CODE"], t["JUMP_LANONLY"], ocode, "l"),
                                         lan_code(t["JUMP_PUCKLAN_CODE"], t["JUMP_PUCKLAN"], ocode, "p")) if c]
                else:
                    mine, other, fix = g["CLIENT_IPS"].split(), t["CLIENT_IPS"].split(), "take it out of one CLIENT_IPS"
                for x in mine:
                    if x in other:
                        die(f"puck '{p}' on the same gateway also uses {x}: a jump code or client goes to one puck "
                            f"({fix})")

    def link_avoid(self) -> str:
        """The TPK_LINK of the puck's links to its other gateways."""
        links = []
        for o in self.gateways():
            if o != self.gw_name:
                link = read_settings(gateway_file(self.puck_name, o)).get("TPK_LINK", "")
                if link:
                    links.append(link)
        return " ".join(links)


__all__ = ["Session", "Stop"]
