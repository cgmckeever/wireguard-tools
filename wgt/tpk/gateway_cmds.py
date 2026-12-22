"""One gateway's commands, on the gateway loaded now: link, exit (its jumps),
client, mode, disable/enable, its tests, and taking it all away."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from typing import List

from .. import store
from .core import die, lan_as, log, out, result, words
from .reach import AS_ROOT, TRACE_URL, Reach

# A jump's state in wgt's jump list: the column before CLIENTS and ENDPOINT, the row's last
# two (a label may hold any words, "up" among them).
STATE_WORDS = re.compile(r"(up, no WARP|partly up|idle|up)( \([0-9]+ active\))?(?=\s+[0-9]+\s+\S+\s*$)")


def jump_name(row: str) -> str:
    """A jump list row's NAME, as wgt shows it (store.jump_display), without its routes."""
    rest = row.split(None, 1)[1] if len(row.split(None, 1)) == 2 else ""
    m = STATE_WORDS.search(rest)
    name = rest[:m.start()].rstrip() if m else rest.strip()
    return re.sub(r" \(routes [^)]*\)$", "", name)

PROVIDER = "puck"   # whose network a puck's jumps are, for people: "Home (puck)"


def pause(seconds: float) -> None:
    if not os.environ.get("TPK_TEST_NOWAIT"):
        time.sleep(seconds)


class GatewayCmds(Reach):
    """One gateway's commands, on the gateway loaded now."""

    def need_link_here(self) -> None:
        if not self.ids["LINK_NET"]:
            die(f"no link to {self.gw_name} yet: tpk-ctl {self.puck_name}.{self.gw_name} link first")

    # --- link ---

    def cmd_link(self) -> None:
        g, ids = self.g, self.ids
        self.gateway_config(show=False)
        self.install_exit_script()
        # The subnet first: the puck's interfaces are named from it. What the gateway picks
        # for an empty TPK_LINK or PUCK_PORT is kept in the gateway's settings for good.
        if not g["TPK_LINK"] or not g["PUCK_PORT"]:
            self.link_avoid_v = self.link_avoid()
            self.confirm_gateway(f"the link {ids['LINK_IF']}")
            avoid = f" (not {self.link_avoid_v}: the puck's other links)" if self.link_avoid_v else ""
            log(f"gateway: choosing the link's subnet and port{avoid}")
            rc, got = self.run("gateway", "wgt gateway", "pick", capture=True)
            self.must(rc)
            picked = result("LINK", got)
            if picked and picked != g["TPK_LINK"]:
                g["TPK_LINK"] = picked
                self.save("TPK_LINK", picked)
                self.link_ids()
            picked = result("PORT", got)
            if picked and picked != g["PUCK_PORT"]:
                g["PUCK_PORT"] = picked
                self.save("PUCK_PORT", picked)
            if self.dry and not g["TPK_LINK"]:
                host, taken = 0, self.link_avoid_v.split()
                while f"10.99.0.{host}/30" in taken:
                    host += 4
                g["TPK_LINK"] = f"10.99.0.{host}/30"
                self.link_ids()
                log(f"[dry-run] the gateway would pick TPK_LINK (say {g['TPK_LINK']}) and PUCK_PORT if empty")
        ids = self.ids
        log(f"puck: WireGuard and its key ({ids['PK_IF']})")
        self.puck_pubkey = result("PUBKEY", self.run("puck", "puck.sh", "link", capture=True)[1])
        if not self.puck_pubkey and not self.dry:
            die("the puck didn't report its public key")
        routing = (f", routing and a kill switch for {g['CLIENT_IPS']}"
                   if g["TPK_ROUTING"] == "tpk" and g["CLIENT_IPS"] else "")
        self.confirm_gateway(f"the link {ids['LINK_IF']}{routing}")
        log(f"gateway: the link {ids['LINK_IF']}")
        rc, got = self.run("gateway", "wgt gateway", "link", capture=True)
        self.must(rc)
        self.gateway_pubkey = result("PUBKEY", got)
        if not self.gateway_pubkey and not self.dry:
            die("the gateway didn't report its public key")
        self.gateway_pubkey = self.gateway_pubkey or "dry-run"
        log(f"puck: the link ({ids['PK_IF']})")
        self.must(self.run("puck", "puck.sh", "link", quiet_out=True)[0])
        self.note_code("link")
        self.forget_link_key()          # a rebuilt link may lead to a reflashed puck: learn its key afresh
        log("waiting for the first handshake")
        if not self.dry:
            pause(8)
        if self.run("puck", "puck.sh", "test-link")[0]:
            log(f"the link isn't fully up yet: run tpk-ctl {self.puck_name}.{self.gw_name} test in a minute")

    # --- the jumps (wgt routing) ---

    def gateway_list(self, *args: str) -> str:
        """A wgt list on the gateway that a decision rests on (whose jump a code is, which
        configs are on): its output, or a stop when wgt-ctl couldn't give it. A failed list is
        never read as an empty one: that would replace someone's jump, or call the puck's
        clients off while they still route through it."""
        rc, got = self.wgt_gateway(*args, capture=True, quiet_err=True)
        if rc:
            die(f"couldn't read {self.gw_name}'s {' '.join(a for a in args if not a.startswith('-'))} "
                f"(wgt-ctl exit {rc}): nothing was changed; try again once it answers")
        return got

    def jump_owner(self, code: str, port: str) -> str:
        """Is the gateway's jump <code> this puck's? "none", "ours" (it points at this puck's
        link, port <port>), or the endpoint it points at instead. Stops when the gateway
        can't say (gateway_list)."""
        ep = ""
        for line in self.gateway_list("jump", "list").splitlines():
            f = line.split()
            if f and f[0] == code:
                ep = f[-1]
                break
        if not ep:
            return "none"
        return "ours" if ep == f"{self.ids['PUCK_LINK']}:{port}" else ep

    def guard_jump(self, code: str, port: str) -> None:
        """Stop before touching a jump that belongs to something else: wgt jump add on an
        existing code replaces it, and remove deletes it. TPK_TAKEOVER=1 allows it."""
        if self.dry:
            return
        owner = self.jump_owner(code, port)
        if owner in ("none", "ours"):
            return
        if os.environ.get("TPK_TAKEOVER") != "1":
            die(f"{self.gw_name} already has a jump '{code}', pointing at {owner}, not this puck: set JUMP_CODE "
                "(or JUMP_LAN_CODE, JUMP_LANONLY_CODE, JUMP_PUCKLAN_CODE) to another code, or TPK_TAKEOVER=1 to take "
                "it over")
        log(f"jump '{code}' points at {owner}; taking it over (TPK_TAKEOVER=1)")

    def jump_port(self, kind: str) -> str:
        return {"lan": self.ids["RTUN_LAN_PORT"], "lanonly": self.ids["RTUN_LO_PORT"],
                "pucklan": self.ids["RTUN_PL_PORT"]}.get(kind, self.ids["RTUN_PORT"])

    def add_jump(self, kind: str, code: str, label: str) -> None:
        """The puck's rtun, added to wgt as a jump. lanonly: a routes-only jump sending only the
        LAN the puck is on into it, as the link's LAN_MAP (10.100.n.0/24: the puck maps it onto
        whatever LAN it's on, so the routes never go stale); one there already with other routes
        (an older tunnel-puck routed the LAN itself) is moved to it. pucklan: the same for the
        puck's own LAN (a router's), as the link's PUCK_MAP (10.101.n.0/24)."""
        self.guard_jump(code, self.jump_port(kind))
        rc, got = self.run("puck", "puck.sh", "jump", kind, capture=True)
        self.must(rc)
        file, lan = result("JUMPFILE", got), ""
        if kind in ("lanonly", "pucklan"):
            lan = result("LAN", got) or self.ids["LAN_MAP" if kind == "lanonly" else "PUCK_MAP"]
            puck_lan = result("PUCK_LAN", got)
            whose = "the puck's LAN" if kind == "lanonly" else "the puck's own LAN"
            if puck_lan:
                log(f"{whose} {puck_lan} is reached as {lan} ({lan_as(puck_lan, lan)})")
            elif not self.dry:
                why = "its uplink" if kind == "lanonly" else "its lan network"
                log(f"the puck has no LAN right now ({why} has no IPv4 address?): {lan} reaches it once it has")
        routes = f" --routes {lan}" if lan else ""
        if file:
            self.confirm_gateway(f"wgt jump add {code}{routes}")
            log(f"gateway: wgt jump add {code}{routes} "
                "(the jump file goes puck -> gateway through a pipe, never shown)")
            if self.dry:
                log(f"[dry-run] would pipe {file} into wgt jump add {code}")
                return
            sys.stdout.flush()
            src = subprocess.Popen([*self.puck_argv("-n"), f"{AS_ROOT} cat {file}"], stdout=subprocess.PIPE)
            assert src.stdout is not None
            extra = ["--routes", lan] if lan else []
            rc = self.wgt_gateway("jump", "add", code, "-", "--label", label, "--provider", PROVIDER, *extra, "--yes",
                                  stdin=src.stdout)[0]
            src.stdout.close()
            if src.wait() != 0:
                die(f"couldn't read the jump file on the puck ({file}): tpk-ctl {self.puck_name}.{self.gw_name} exit "
                    "tries again")
            if rc:
                die(f"wgt jump add {code} failed; the jump file stays on the puck ({file}) so tpk-ctl exit can try "
                    "again with TPK_RENEW=1")
            self.must(self.run("puck", "puck.sh", "jump-done", kind)[0])
        elif not self.dry:
            listing = self.gateway_list("jump", "list")
            if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])", listing):
                die(f"the puck's rtun exists but {self.gw_name} has no jump '{code}': run TPK_RENEW=1 "
                    f"tpk-ctl {self.puck_name}.{self.gw_name} exit")
            log(f"jump '{code}' is already on {self.gw_name}")
            # Its label as the settings say now: one from before providers, or a JUMP_*_LABEL changed.
            row = next((r for r in listing.splitlines() if r.split()[:1] == [code]), "")
            want = store.jump_display(label, PROVIDER)
            if jump_name(row) != want:            # exact: "Pat's home (puck)" isn't "home (puck)"
                self.confirm_gateway(f"wgt jump label {code} (now: {want})")
                if self.wgt_gateway("jump", "label", code, label, "--provider", PROVIDER, "--yes")[0]:
                    die(f"wgt jump label {code} failed")
            if lan:
                self.follow_lan(code, lan)
        else:
            log(f"[dry-run] would check jump '{code}' is on {self.gw_name}, labelled "
                f"{store.jump_display(label, PROVIDER)} (wgt jump label, if it isn't)")

    @staticmethod
    def routes_of(text: str) -> str:
        """wgt jump routes' answer: cidr[,cidr], or none (a jump that takes all traffic);
        empty when it printed nothing."""
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        return lines[-1].replace(" ", "").replace("\r", "") if lines else ""

    def jump_routes(self, code: str) -> str:
        """What wgt sends into that jump (routes_of). Stops when wgt-ctl can't say
        (gateway_list): a failed read is never taken for an empty answer, since follow_lan
        would then rewrite the jump's routes on it."""
        return self.routes_of(self.gateway_list("jump", "routes", code))

    def follow_lan(self, code: str, lan: str) -> None:
        """A LAN jump's routes become its map (LAN_MAP, PUCK_MAP), if they aren't already."""
        now = self.jump_routes(code)
        if not now:
            die(f"wgt jump routes {code} gave nothing (is wgt on {self.gw_name} up to date?)")
        if now == lan:
            log(f"jump '{code}' sends {lan} into the puck: its LAN, mapped")
            return
        self.confirm_gateway(f"wgt jump routes {code} {lan}")
        log(f"gateway: jump '{code}' sent {now} into the puck; its LAN is reached as {lan} now, "
            f"whatever LAN the puck is on: wgt jump routes {code} {lan}")
        if self.wgt_gateway("jump", "routes", code, lan, "--yes")[0]:      # confirm_gateway asked
            die(f"wgt jump routes {code} {lan} failed")

    def cmd_exit(self) -> None:
        g = self.g
        self.gateway_config(show=False)
        self.need_link_here()
        if g["TPK_ROUTING"] == "tpk":
            log(f"puck: DNS for {self.gw_name}'s puck-exit clients")
            self.must(self.run("puck", "puck.sh", "dns")[0])
            return
        self.install_exit_script()
        self.add_jump("main", g["JUMP_CODE"], g["JUMP_LABEL"])
        if g["JUMP_LAN_CODE"]:
            self.require("JUMP_LAN_LABEL")
            self.add_jump("lan", g["JUMP_LAN_CODE"], g["JUMP_LAN_LABEL"])
        if g["JUMP_LANONLY_CODE"]:
            self.require("JUMP_LANONLY_LABEL")
            self.add_jump("lanonly", g["JUMP_LANONLY_CODE"], g["JUMP_LANONLY_LABEL"])
        if g["JUMP_PUCKLAN_CODE"]:
            self.require("JUMP_PUCKLAN_LABEL")
            self.add_jump("pucklan", g["JUMP_PUCKLAN_CODE"], g["JUMP_PUCKLAN_LABEL"])
        log(f"next: tpk-ctl {self.puck_name}.{self.gw_name} client <device> to give a device a config through the puck")

    # --- clients and modes ---

    def cmd_client(self, args: List[str]) -> None:
        g = self.g
        if g["TPK_ROUTING"] != "wgt":
            die("tpk-ctl client is for TPK_ROUTING=wgt; with tpk, list the config's address in CLIENT_IPS and run "
                "tpk-ctl link")
        device, egress, lan, puck, allowed = "", False, False, False, ""
        use = "tpk-ctl client <device> ([--egress] [--lan] | --puck) [--allowed-ips <cidrs>]"
        rest = list(args)
        while rest:
            a = rest.pop(0)
            if a == "--egress":
                egress = True
            elif a == "--lan":
                lan = True
            elif a == "--puck":
                puck = True
            elif a == "--allowed-ips":
                # What the device sends into the tunnel (a split tunnel); wgt checks the CIDRs.
                if not rest or not rest[0].strip() or rest[0].startswith("-"):
                    die(f"{use}: --allowed-ips needs a comma list, like \"192.168.101.0/24, 10.9.0.0/16\"")
                allowed = rest.pop(0)
            elif a.startswith("-"):
                die(use)
            else:
                if device:
                    die(f"{use} (one device)")
                device = a
        if not device:
            die(use)
        exit_cmd = f"tpk-ctl {self.puck_name}.{self.gw_name} exit"
        if puck and (egress or lan):
            die(f"{use}: --puck is the puck's own LAN only, without --egress or --lan")
        if puck:
            code = g["JUMP_PUCKLAN_CODE"]
            if not code:
                die(f'no puck-LAN jump for --puck: set JUMP_PUCKLAN="yes" in {self.conf}, then {exit_cmd}')
        elif not lan:
            code = g["JUMP_CODE"]
        elif egress:
            code = g["JUMP_LAN_CODE"]
            if not code:
                die(f'no LAN jump for --egress --lan: set JUMP_LAN="yes" in {self.conf}, then {exit_cmd}')
        else:
            code = g["JUMP_LANONLY_CODE"]
            if not code:
                die(f'no LAN-only jump for --lan: set JUMP_LANONLY="yes" in {self.conf}, then {exit_cmd} '
                    "(--egress --lan: the internet too)")
        split = ["--allowed-ips", allowed] if allowed else []
        shown = f' --allowed-ips "{allowed}"' if allowed else ""
        self.confirm_gateway(f"wgt client add {device} --exit {code}{shown}")
        self.must(self.wgt_gateway("client", "add", device, "--exit", code, "--warp", "off", *split, "--no-qr",
                                   "--yes")[0])
        if g["TPK_DISABLED"] == "yes":
            log(f"note: {self.gw_name} is disabled, but this new config works now (disable again to turn it off too)")
        if allowed:
            log(f"{code}.{device}: only {allowed} into the tunnel, the rest from where the device is (a split tunnel; "
                f"a config that was there already keeps its own: bin/wgt-ctl {g['WGT_SERVER']} client rotate "
                f"{code}.{device} --allowed-ips ...)")
        elif code == g["JUMP_LANONLY_CODE"]:
            log(f"{code}.{device}: the friend's LAN through the puck, the internet from {self.gw_name}")
        elif code == g["JUMP_PUCKLAN_CODE"]:
            log(f"{code}.{device}: the puck's own LAN as {self.ids['PUCK_MAP']}, the internet from {self.gw_name}")
        log(f"made {code}.{device} on {self.gw_name}; wgt-ctl put it in ~/wg-tunnels/devices/{device}/config/ "
            f"(or: bin/wgt-ctl {g['WGT_SERVER']} client show {code}.{device} --qr)")

    def cmd_mode(self, args: List[str]) -> None:
        """What the gateway's clients reach through the puck. --egress: the internet from the
        friend's IP (the default); with --lan, the friend's LAN as well. --lan alone is per
        device, the LAN-only jump. No flags: print the mode."""
        egress, lan, ifc = False, False, ""
        for a in args:
            if a == "--egress":
                egress = True
            elif a == "--lan":
                lan = True
            elif a.startswith("-"):
                die("tpk-ctl mode [--egress] [--lan] [<interface>]")
            else:
                ifc = a
        self.need_link_here()
        ifc = ifc or (self.ids["PK_IF"] if self.g["TPK_ROUTING"] == "tpk" else self.ids["RTUN_IF"])
        if not egress and not lan:
            out(f"{self.gw_name} {ifc}: {result('MODE', self.run('puck', 'puck.sh', 'mode', ifc, capture=True)[1])}")
            return
        if not egress:
            p, v = self.puck_name, self.gw_name
            die("--lan alone (the friend's LAN, with the internet from the gateway) is per device: "
                f'JUMP_LANONLY="yes" in {self.conf}, tpk-ctl {p}.{v} exit, then '
                f"tpk-ctl {p}.{v} client <device> --lan (--egress --lan here gives both to every client)")
        self.must(self.run("puck", "puck.sh", "mode", ifc, "egress+lan" if lan else "egress")[0])

    # --- tests ---

    def test_way_out(self) -> int:
        """With wgt: do clients leave from the puck's network? wgt's jump test traces out
        through the jump without WARP, and the IP it sees must be the puck's own."""
        what = "clients exit from the puck's network"
        if self.g["TPK_ROUTING"] != "wgt":
            out(f"SKIP  {what} (tested with TPK_ROUTING=wgt only)")
            return 0
        got = self.to("puck", f"curl -4 -fsS -m 10 {TRACE_URL}", capture=True, quiet_err=True).stdout or ""
        puck_ip = "\n".join(line[3:] for line in got.splitlines() if line.startswith("ip="))
        code = self.g["JUMP_CODE"]
        sys.stdout.flush()
        r = subprocess.run([self.wgt_ctl, self.g["WGT_SERVER"], "jump", "test", code], text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        said = (r.stdout or "").rstrip("\n")
        jump_ip = ""
        for line in said.splitlines():
            if f"jump {code}: plain traffic exits through the jump" in line:
                m = re.match(r".*\(ip=([^ )]*)", line)
                if m:
                    jump_ip += ("\n" if jump_ip else "") + m.group(1)
        if not puck_ip:
            out(f"FAIL  {what}: the puck got no answer from {TRACE_URL}")
            return 1
        if not jump_ip:
            out(f"FAIL  {what}: wgt jump test {code} gave no plain trace (is wgt on {self.gw_name} up to date?):")
            for line in said.splitlines():
                if re.search(r"FAIL|ERROR|error|unexpected", line):
                    out("      " + line.lstrip(" "))
            return 1
        if jump_ip == puck_ip:
            out(f"PASS  {what}: {jump_ip} (wgt jump test {code}, without WARP)")
            return 0
        out(f"FAIL  clients exit from {jump_ip}, not the puck's network ({puck_ip})")
        return 1

    def test_lan_routes(self, kind: str = "lanonly") -> int:
        """A LAN jump sends its map into the puck (which maps it onto that LAN): the LAN-only
        jump the link's LAN_MAP (the LAN the puck is on), the puck-LAN jump its PUCK_MAP (the
        puck's own LAN)."""
        fix = f"tpk-ctl {self.puck_name}.{self.gw_name} exit"
        if kind == "pucklan":
            code, want, step, name = self.g["JUMP_PUCKLAN_CODE"], self.ids["PUCK_MAP"], "own-lan", "puck-LAN"
        else:
            code, want, step, name = self.g["JUMP_LANONLY_CODE"], self.ids["LAN_MAP"], "lan", "LAN-only"
        lan = result("LAN", self.run("puck", "puck.sh", step, capture=True, quiet_err=True)[1])
        rc, got = self.wgt_gateway("jump", "routes", code, capture=True, quiet_err=True)
        if rc:        # a test reports a failed read, and goes on; it doesn't stop the others
            out(f"FAIL  couldn't read {self.gw_name}'s jump routes {code} (wgt-ctl exit {rc}): "
                f"is {self.gw_name} reachable? ({fix})")
            return 1
        routes = self.routes_of(got)
        if not routes:
            out(f"FAIL  wgt jump routes {code} gave nothing: is the jump on {self.gw_name}, "
                f"and wgt up to date? ({fix})")
            return 1
        if routes != want:
            out(f"FAIL  the {name} jump {code} sends {routes} into the puck, not its LAN as {want}: "
                f"{fix} (it moves them)")
            return 1
        if not lan:
            out(f"INFO  the {name} jump {code} sends {want} into the puck, which has no LAN right now")
            return 0
        out(f"PASS  the {name} jump {code} sends {want} into the puck: its LAN {lan}, {lan_as(lan, want)}")
        return 0

    def test_gateway(self) -> int:
        """The loaded gateway: the puck's end of its link, the gateway's, then end to end."""
        g, rc = self.g, 0
        if not self.ids["LINK_NET"]:
            out(f"FAIL  no link to {self.gw_name} yet (tpk-ctl {self.puck_name}.{self.gw_name} link)")
            return 1
        if g["TPK_DISABLED"] == "yes":
            off = f" ({g['TPK_DISABLED_CONFIGS']})" if g["TPK_DISABLED_CONFIGS"] else ""
            out(f"INFO  {self.gw_name} is disabled: its clients of the puck are off{off} "
                f"(tpk-ctl {self.puck_name}.{self.gw_name} enable)")
        log(f"puck: the link to {self.gw_name} ({self.ids['PK_IF']})")
        # OFF=link or OFF=clients: switched off on the puck's page, so what needs it isn't tested.
        lrc, text = self.run("puck", "puck.sh", "test-link", capture=True)
        off = ""
        for line in text.splitlines():
            if line.startswith("OFF="):
                off = line[4:]
            else:
                out(line)
        if lrc:
            rc = 1
        if off == "link":
            return rc
        log(f"gateway {self.gw_name} ({g['GATEWAY_SSH']})")
        if self.run("gateway", "wgt gateway", "test")[0]:
            rc = 1
        if off == "clients":
            return rc
        if not self.dry and g["TPK_ROUTING"] == "wgt" and g["JUMP_LANONLY_CODE"] and self.test_lan_routes():
            rc = 1
        if not self.dry and g["TPK_ROUTING"] == "wgt" and g["JUMP_PUCKLAN_CODE"] and self.test_lan_routes("pucklan"):
            rc = 1
        if not self.dry:
            log(f"end to end through {self.gw_name} (a client's way out; up to 30s while wgt brings the jump up)")
            if self.test_way_out():
                rc = 1
        return rc

    # --- disable and enable ---

    def jump_configs(self, which: str, codes: List[str]) -> List[str]:
        """The gateway's client configs whose exit is one of these jumps; on: without the
        ones disabled already. Stops when the gateway can't say (gateway_list)."""
        found = []
        for line in self.gateway_list("client", "list", "--tsv").splitlines():
            f = line.split("\t")
            exit_ = f[1] if len(f) > 1 else ""
            last = f[3] if len(f) > 3 else ""
            if f" {exit_} " in f" {' '.join(codes)} " and (which == "all" or last != "disabled"):
                found.append(f[0])
        return found

    def off_add(self, *names: str) -> None:
        seen: List[str] = []
        for n in self.g["TPK_DISABLED_CONFIGS"].split() + list(names):
            if n and n not in seen:
                seen.append(n)
        self.g["TPK_DISABLED_CONFIGS"] = words(seen)
        self.save("TPK_DISABLED_CONFIGS", self.g["TPK_DISABLED_CONFIGS"])

    def off_drop(self, name: str) -> None:
        self.g["TPK_DISABLED_CONFIGS"] = words([n for n in self.g["TPK_DISABLED_CONFIGS"].split() if n != name])
        self.save("TPK_DISABLED_CONFIGS", self.g["TPK_DISABLED_CONFIGS"])

    def of_device(self, device: str, names: List[str]) -> List[str]:
        return [n for n in names for code in self.jump_codes() if n == f"{code}.{device}"]

    def cmd_disable(self, device: str = "") -> None:
        """The puck's clients on this gateway (or one device's) off; the link and rtun stay up,
        nothing is deleted. wgt: wgt client disable. tpk: the whole gateway only, the link
        rebuilt without CLIENT_IPS's routing, so the kill switch blocks them."""
        g, p, v = self.g, self.puck_name, self.gw_name
        self.gateway_config(show=False)
        self.need_link_here()
        if g["TPK_ROUTING"] == "tpk":
            if device:
                die("one device at a time needs TPK_ROUTING=wgt; with tpk, take its address out of CLIENT_IPS "
                    f"(in {self.conf}) and run link")
            # Run again, it rebuilds the link the same way: a disable that stopped part-way finishes.
            again = " (again: making sure)" if g["TPK_DISABLED"] == "yes" else ""
            self.confirm_gateway(f"disable{again}: no routing to the puck for {g['CLIENT_IPS']} "
                                 "(the kill switch blocks them)")
            if self.dry:
                log('[dry-run] would rebuild the link without their routing, then save TPK_DISABLED="yes"')
                return
            g["TPK_DISABLED"] = "yes"         # the link is built from it ...
            self.cmd_link()
            self.save("TPK_DISABLED", "yes")  # ... and it's saved once that's done
            log(f"{v} disabled: its puck-exit clients get no internet (tpk-ctl {p}.{v} enable)")
            return
        # Whatever is still on goes off, every time: a disable that stopped part-way (or a
        # config added since) is finished by running it again.
        names = self.jump_configs("on", self.jump_codes())
        if not device and not names and g["TPK_DISABLED"] == "yes":
            off = f" ({g['TPK_DISABLED_CONFIGS']})" if g["TPK_DISABLED_CONFIGS"] else ""
            log(f"{v} is disabled already{off}: nothing on its jumps is on")
            return
        if device:
            names = self.of_device(device, names)
        if device and not names and not self.dry:
            log(f"{v}: {device} has no config on the puck's jump that's on (wgt client list)")
            return
        self.confirm_gateway(f"disable: wgt client disable {words(names) or '(no configs on the jump yet)'}")
        if self.dry:
            log(f"[dry-run] would disable {device or 'the puck'}'s configs on jump(s) {words(self.jump_codes())}")
            return
        for c in names:
            if self.wgt_gateway("client", "disable", c, "--yes")[0]:
                die(f"wgt client disable {c} failed; the ones before it are off and listed in TPK_DISABLED_CONFIGS "
                    f"(the gateway isn't marked disabled: tpk-ctl {p}.{v} disable again finishes it)")
            self.off_add(c)
        if not device:
            self.save("TPK_DISABLED", "yes")   # only now: every one of them is off
        log(f"{v}: {words(names) or 'nothing'} off; the link and rtun stay up "
            f"(tpk-ctl {p}.{v} enable{' ' + device if device else ''})")

    def cmd_enable(self, device: str = "") -> None:
        """What disable turned off (that device's, or all of it) back on; tpk: the routing."""
        g, v = self.g, self.gw_name
        self.gateway_config(show=False)
        self.need_link_here()
        if g["TPK_ROUTING"] == "tpk":
            if device:
                die("one device at a time needs TPK_ROUTING=wgt")
            if g["TPK_DISABLED"] != "yes":
                log(f"{v} isn't disabled")
                return
            self.confirm_gateway(f"enable: routing to the puck for {g['CLIENT_IPS']}")
            if self.dry:
                log("[dry-run] would clear TPK_DISABLED and rebuild the link")
                return
            self.save("TPK_DISABLED", "")
            g["TPK_DISABLED"] = ""
            self.cmd_link()
            log(f"{v} enabled")
            return
        names = g["TPK_DISABLED_CONFIGS"].split()
        if device:
            names = self.of_device(device, names)
        if not names and (device or g["TPK_DISABLED"] != "yes"):
            log(f"{v}: nothing {'of ' + device + ' ' if device else ''}that disable turned off")
            return
        self.confirm_gateway(f"enable: wgt client enable {words(names) or '(none were turned off)'}")
        if self.dry:
            log(f"[dry-run] would enable {words(names)}")
            return
        for c in names:
            if self.wgt_gateway("client", "enable", c, "--yes")[0]:
                die(f"wgt client enable {c} failed; still off: {g['TPK_DISABLED_CONFIGS']}")
            self.off_drop(c)
        if g["TPK_DISABLED"] == "yes":        # anything back on: the gateway isn't wholly off any more
            self.save("TPK_DISABLED", "")
        log(f"{v}: {words(names) or 'nothing'} back on")

    # --- taking it away ---

    def undo_gateway(self) -> None:
        """The loaded gateway's part, all of it: with wgt the configs made through the puck's
        jumps, then the jumps; then the link on both ends. A config made again gets new keys."""
        g, ids = self.g, self.ids
        self.route_around(self.gw_name)
        jumps: List[str] = []
        configs = ""
        if g["TPK_ROUTING"] == "wgt" and ids["LINK_NET"]:
            for code, kind in ((g["JUMP_CODE"], "main"), (g["JUMP_LAN_CODE"], "lan"),
                               (g["JUMP_LANONLY_CODE"], "lanonly"), (g["JUMP_PUCKLAN_CODE"], "pucklan")):
                if not code:
                    continue                 # that LAN jump is off
                if self.dry:
                    jumps.append(code)
                    continue
                owner = self.jump_owner(code, self.jump_port(kind))
                if owner == "ours":
                    jumps.append(code)
                elif owner != "none":
                    log(f"leaving jump '{code}': it isn't this puck's")
            if jumps and not self.dry:
                configs = words(self.jump_configs("all", jumps))
        listed = "".join(f" {j}" for j in jumps)
        what = "remove"
        if self.dry and jumps:
            what = f"{what} the configs on jump(s){listed} (none listed in a dry run), then"
        elif configs:
            what = f"{what} the configs {configs}, then"
        if jumps:
            what = f"{what} jump(s){listed},"
        kill = " and its kill switch" if g["TPK_ROUTING"] == "tpk" else ""
        self.confirm_gateway(f"{what} the link {ids['LINK_IF']}{kill}")
        if self.dry:
            log(f"[dry-run] would {what} the link {ids['LINK_IF']}{kill}")
        for c in configs.split():
            log(f"{self.gw_name}: wgt client remove {c}")
            if self.wgt_gateway("client", "remove", c, "--yes")[0]:
                die(f"wgt client remove {c} failed; the jump and link are still there")
        for j in jumps:
            log(f"{self.gw_name}: wgt jump remove {j}")
            if self.wgt_gateway("jump", "remove", j, "--yes")[0]:
                die(f"wgt jump remove {j} failed; the link is still there")
        self.must(self.run("gateway", "wgt gateway", "undo")[0])
        if ids["LINK_NET"]:
            self.must(self.run("puck", "puck.sh", "undo-link")[0])
