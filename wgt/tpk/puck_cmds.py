"""The puck's own commands (new, config, ssh-config, init, wifi, ssh, reboot,
shutdown), the ones about its gateways (gateway add|list|remove), and the ones
about everything (test, all, undo)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import List

from ..ctl import appliance, home
from ..errors import WgtError
from .core import (
    OPEN_FLAG,
    Stop,
    ask_yes,
    die,
    gateway_file,
    have_tty,
    is_command,
    log,
    out,
    private_dir,
    puck_file,
    pucks,
    read_list,
    read_settings,
    result,
    shown,
    tty_line,
    wifi_file,
    wifi_list_or_stop,
    wifi_password,
    write_private,
)
from .gateway_cmds import pause
from .status import Status


def cmd_new(session, args: List[str]) -> None:
    """A new puck's settings file from the template (and, with --wifi or a yes, its Wi-Fi
    list), asking for the name when it isn't given."""
    name, wifi = "", False
    for a in args:
        if a == "--wifi":
            wifi = True
        else:
            name = a
    if not name:
        if not have_tty():
            die("tpk-ctl new <name> [--wifi]")
        name = tty_line("Name for the new puck (up to 10 of a-z, 0-9 and -, starting with a letter): ")
    session.idsh.puck_name_ok(name)
    if is_command(name):
        die(f"'{name}' is a command word: pick another name")
    f, w = puck_file(name), wifi_file(name)
    if os.path.exists(f):
        die(f"{shown(f)} already exists")
    if session.dry:
        log(f"[dry-run] would make {shown(f)}" + (f" and {shown(w)}" if wifi else ""))
        return
    try:
        home.make_dir(os.path.dirname(f))
    except WgtError as e:
        raise Stop(1, f"tpk-ctl: {e}") from None
    _copy_private(os.path.join(session.examples, "puck.conf.example"), f)
    log(f"made {shown(f)}: fill it in, then bin/tpk-ctl {name} config")
    if not wifi and have_tty() and not os.path.exists(w):
        wifi = ask_yes(f"A Wi-Fi list for it too ({shown(w)})?")
    if wifi and os.path.exists(w):
        log(f"{shown(w)} is there already: the box's Wi-Fi list, kept (wrt-ctl uses the same one)")
    elif wifi:
        _copy_private(home.wifi_example(session.repo), w)
        log(f"made {shown(w)}: one name::password per line, most preferred first")
    log(f"then: tpk-ctl {name} init (1.2c), and tpk-ctl {name} gateway add <gateway> for each gateway it serves (2.1)")


def _copy_private(src: str, dst: str) -> None:
    with open(src, encoding="utf-8") as f:
        write_private(dst, f.read())


def ssh_entry(host: str, user: str, cloudflared: str) -> str:
    """The ~/.ssh/config entry for a puck's emergency door, through cloudflared."""
    return f"Host {host}\n" + (f"    User {user}\n" if user else "") + \
        f"    ProxyCommand {cloudflared} access ssh --hostname %h\n"


def cmd_ssh_install(session) -> None:
    """Every puck's emergency door in ~/.config/tunnel-puck/ssh_config (rewritten each time),
    and one Include line for it at the top of ~/.ssh/config (added once, after a backup)."""
    h = os.environ.get("HOME", "")
    file, user_conf = os.path.join(h, ".config", "tunnel-puck", "ssh_config"), os.path.join(h, ".ssh", "config")
    include = f"Include {file}"
    if session.dry:
        log(f"[dry-run] would rewrite {shown(file)} and add '{include}' to {shown(user_conf)}")
        return
    os.makedirs(os.path.dirname(file), exist_ok=True)
    text = ("# tunnel-puck: the pucks' emergency doors (SSH_CLOUDFLARE), for your own ssh.\n"
            "# Made by bin/tpk-ctl ssh-config install, rewritten each time.\n")
    n = 0
    for o in pucks():
        found = read_settings(puck_file(o))
        door = found.get("SSH_CLOUDFLARE", "")
        if not door:
            continue                    # no emergency door for this puck
        lan = found.get("SSH_LAN", "")
        text += f"\n# {o}\n" + ssh_entry(door, lan.split("@", 1)[0] if "@" in lan else "", session.cloudflared_bin())
        n += 1
    _install_600(file, text)
    log(f"wrote {file}: {n} puck(s) with an emergency door")
    os.makedirs(os.path.join(h, ".ssh"), exist_ok=True)
    os.chmod(os.path.join(h, ".ssh"), 0o700)
    old = ""
    if os.path.isfile(user_conf):
        with open(user_conf, encoding="utf-8") as f:
            old = f.read()
        if include in old.splitlines():
            log(f"{user_conf} already includes it")
            return
        backup = f"{user_conf}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
        shutil.copy2(user_conf, backup)
        log(f"backed up {user_conf} to {backup}")
    # At the top: an Include further down could fall inside a Host block, and apply only there.
    _install_600(user_conf, f"{include}\n\n{old}")
    log(f"added '{include}' at the top of {user_conf}")


def _install_600(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class PuckCmds(Status):
    """The puck's commands, and the ones about all its gateways: the top of the chain."""

    def cmd_config(self) -> None:
        out(f"puck: {self.puck_conf}")
        self.show_settings("SSH_LAN", "SSH_CLOUDFLARE", "CF_TOKEN_FILE")
        self.require("SSH_LAN")
        if self.p["SSH_CLOUDFLARE"]:
            self.require("SSH_CLOUDFLARE", "CF_TOKEN_FILE")
            if not os.access(self.p["CF_TOKEN_FILE"], os.R_OK):
                log(f"note: CF_TOKEN_FILE {self.p['CF_TOKEN_FILE']} isn't readable yet (tpk-ctl init needs it: "
                    "step 1.2b)")
        else:
            log("note: no SSH_CLOUDFLARE, so no emergency door: if the links are down after drop-off, the puck "
                "must be power-cycled")
        names = self.the_gateways()
        if not names:
            log(f"note: {self.puck_name} serves no gateway yet: tpk-ctl {self.puck_name} gateway add <gateway>")
        for v in names:
            self.load_gateway(v)
            self.gateway_config()
        log("settings look complete")

    def cmd_ssh_config(self) -> None:
        self.require("SSH_CLOUDFLARE")
        out("# Add to ~/.ssh/config, or let bin/tpk-ctl ssh-config install do it.\n")
        print(ssh_entry(self.p["SSH_CLOUDFLARE"], self.puck_user, self.cloudflared_bin()), end="", flush=True)

    def cmd_init(self) -> None:
        if self.p["SSH_CLOUDFLARE"]:
            f = self.p["CF_TOKEN_FILE"]
            if not os.access(f, os.R_OK):
                die(f"SSH_CLOUDFLARE is set but CF_TOKEN_FILE ({f}) isn't readable: do step 1.2b first, or empty "
                    "SSH_CLOUDFLARE")
            with open(f, encoding="utf-8") as t:
                token = "".join(t.read().split())
            if not token:
                die(f"CF_TOKEN_FILE ({f}) is empty")
            self.extra["CF_TOKEN"] = token
        self.pick_puck()
        if not self.dry and self.puck_target() == "openwrt" and os.path.exists(wifi_file(self.puck_name)):
            try:
                self.extra["WIFI_LIST"] = self.wifi_list()   # with no uplink yet, init joins its first network
            except (Stop, ValueError) as e:              # ValueError: a list that isn't UTF-8
                log(f"the Wi-Fi list can't be used for init ({getattr(e, 'text', e)}): init goes on without it")
        self.must(self.run("puck", "puck.sh", "init")[0])
        self.extra["WIFI_LIST"] = ""
        self.extra["CF_TOKEN"] = ""

    # --- Wi-Fi ---

    def wifi_list(self) -> str:
        """The puck's Wi-Fi list, checked (core.read_list), most preferred first."""
        file = wifi_file(self.puck_name)
        return read_list(file, f"no Wi-Fi list for {self.puck_name}: cp {shown(home.wifi_example(self.repo))} "
                               f"{shown(file)} (or tpk-ctl new makes it), and fill it in")

    def cmd_ap(self, args: List[str]) -> None:
        """The Wi-Fi the puck broadcasts, from fleet/appliances/<puck>/ap.conf (OpenWrt only;
        the same file wrt-ctl syncs)."""
        sub = args[0] if args else "list"
        if sub == "list" and len(args) <= 1:
            self.must(self.run("puck", "puck.sh", "ap-list")[0])
        elif sub == "sync" and len(args) == 1:
            file = home.appliance_ap(self.puck_name)
            self.extra["AP_LIST"] = read_list(file, f"no access point list for {self.puck_name}: {shown(file)}, one "
                                              "name::password per line (the first is the one on)", bands=True)
            self.must(self.run("puck", "puck.sh", "ap-sync")[0])
            self.extra["AP_LIST"] = ""
        elif sub == "use" and len(args) == 2:
            self.extra["AP_SSID"] = args[1]
            self.must(self.run("puck", "puck.sh", "ap-use")[0])
        else:
            die("tpk-ctl ap [list] | sync | use <name>")

    def confirm_takeover(self) -> None:
        """Before Wi-Fi changes on a puck whose Wi-Fi tool takes over every station (OpenWrt's
        Travelmate): name the stations it would switch off, and ask (TPK_YES=1: yes)."""
        if self.dry or self.puck_target() != "openwrt":
            return
        others = [n for n in self.run("puck", "puck.sh", "wifi-foreign", capture=True)[1].splitlines() if n]
        if not others or os.environ.get("TPK_YES") == "1":
            return
        if not ask_yes(f"On {self.puck_name}, Travelmate takes charge of the Wi-Fi: it switches {', '.join(others)} "
                       "on and off as it uses them (wifi remove all puts them as they were). Continue?"):
            die("stopped; the puck's Wi-Fi is as it was")

    def cmd_check(self) -> int:
        """What's on the puck, and what would clash with tunnel-puck: the puck's own step."""
        rc = self.run("puck", "puck.sh", "check")[0]
        log("nothing on the puck clashes with tunnel-puck" if rc == 0 else
            "fix each CLASH above before init (WARN and INFO are for your information)")
        if rc != 255:
            self.note_appliance()
        return rc

    def note_appliance(self) -> None:
        """What the box is, in its README.md's block (appliance.py): for people, never read."""
        if self.dry:
            return
        r = self.to("puck", "sh -s", input_text=appliance.PROBE, capture=True, quiet_err=True)
        found = appliance.parse(r.stdout or "")
        if r.returncode == 0 and found:
            log(f"noted in {shown(appliance.update_readme(self.puck_name, found, 'tpk-ctl check'))}")

    def cmd_port(self, args: List[str]) -> None:
        """The ethernet port: show it, or move it (OpenWrt: out of the LAN bridge to be the
        uplink, or back). Moving it to the uplink ends a session over that cable."""
        where = args[0] if args else ""
        if where not in ("", "wan", "lan"):
            die("tpk-ctl port [wan|lan]")
        moves = not self.dry and self.puck_target() == "openwrt"     # a Debian puck's step says why it can't
        said = self.run("puck", "puck.sh", "port", capture=True)[1] if (moves or not where) else ""
        role, wanport = result("PORT", said), result("WANPORT", said)
        if not where:
            out(f"{self.puck_name}: " + {
                "wan": "the ethernet port is the uplink",
                "lan": "the ethernet port is the router's LAN",
                "wanport": f"two ports: the wan port ({wanport}) is the uplink, the other the LAN",
                "wanlan": f"two ports, both LAN: the wan port ({wanport}) is a LAN port (the uplink is Wi-Fi only)",
            }.get(role, "the ethernet port: unknown"))
            return
        one_port = role in ("wan", "lan")         # two ports: the LAN port is never moved
        if where == "wan" and moves and one_port and os.environ.get("TPK_YES") != "1" and not ask_yes(
                f"The ethernet port becomes {self.puck_name}'s uplink: what's plugged into it stops being on its "
                "LAN, so reach it through a gateway's link (or its Wi-Fi) afterwards. Continue?"):
            die("stopped; the port is as it was")
        self.must(self.run("puck", "puck.sh", "port", where)[0])
        if moves and one_port and where == "wan" and self.puck_route == "lan":
            log(f"{self.puck_name} may now answer only through a gateway's link: tpk-ctl finds it there next time")

    def cmd_wifi(self, args: List[str]) -> None:
        """The puck's Wi-Fi (its saved networks, through puck.sh). Nothing else is installed or
        rewritten here: the exit script, port helper and LuCI page are link's, exit's and
        init's. Without them (a puck not linked yet), its uplink shows as none."""
        sub = args[0] if args else "list"
        if sub == "list":
            self.must(self.run("puck", "puck.sh", "wifi-list")[0])
        elif sub == "add":
            names = [a for a in args[1:] if a != OPEN_FLAG]
            if len(names) != 1:
                die(f"tpk-ctl wifi add <network name> [{OPEN_FLAG}] (the password: asked for, or on stdin)")
            self.extra["WIFI_SSID"] = names[0]
            if not self.dry:
                self.extra["WIFI_PSK"] = wifi_password(names[0], OPEN_FLAG in args)
            self.confirm_takeover()
            self.must(self.run("puck", "puck.sh", "wifi-add")[0])
            self.extra["WIFI_PSK"] = ""
        elif sub == "remove":
            self.extra["WIFI_SSID"] = args[1] if len(args) > 1 else ""
            if not self.extra["WIFI_SSID"]:
                die("tpk-ctl wifi remove <network name>|all")
            self.must(self.run("puck", "puck.sh", "wifi-remove")[0])
        elif sub == "sync":
            self.extra["WIFI_LIST"] = wifi_list_or_stop(self.wifi_list(), wifi_file(self.puck_name), "tpk-ctl")
            self.confirm_takeover()
            self.must(self.run("puck", "puck.sh", "wifi-sync")[0])
            self.extra["WIFI_LIST"] = ""
        else:
            die("tpk-ctl wifi [list] | add <name> | remove <name>|all | sync")

    def auto_wifi(self) -> None:
        """In all: the puck's Wi-Fi follows its list when there is one; with none, it stays."""
        w = wifi_file(self.puck_name)
        if os.path.exists(w) and not self.wifi_list().strip():
            log(f"{shown(w)} lists no networks: the puck's Wi-Fi is left as it is")
        elif os.path.exists(w):
            log(f"puck: Wi-Fi from {shown(w)}")
            self.cmd_wifi(["sync"])
        else:
            log(f"no {shown(w)}: the puck's Wi-Fi is left as it is")

    # --- a shell, power ---

    def cmd_ssh(self, args: List[str]) -> None:
        """A shell on the puck (or one command), the way pick_puck found. Not in a dry run:
        a command could change anything."""
        if self.dry:
            log(f"[dry-run] on {self.puck}: {' '.join(args) if args else 'a shell'}")
            return
        sys.stdout.flush()
        flags = ["-t"] if sys.stdin.isatty() else []      # a terminal only when there's one to give it
        self.must(subprocess.run(self.puck_argv(*flags) + args).returncode)

    def cmd_power(self, what: str) -> None:
        """Restart the puck or power it off. The ssh session ends with it, so its exit status
        says nothing; a reboot then waits for the puck."""
        asking = what == "shutdown" and not self.dry and os.environ.get("TPK_YES") != "1"
        if asking and not ask_yes(f"Power off {self.puck_name}? Away from home, someone must unplug and replug "
                                  "it to bring it back."):
            die("stopped; the puck is still on")
        verb = "reboot" if what == "reboot" else "poweroff"
        if self.dry:
            log(f"[dry-run] on {self.puck}: {verb}")
            return
        from .reach import AS_ROOT
        self.to("puck", f"{AS_ROOT} {verb}", quiet_err=True)         # reboot(8), poweroff(8): systemd's and BusyBox's
        if what == "shutdown":
            log(f"{self.puck_name} is shutting down: unplug it once its activity light has stopped (about 10 seconds)")
            return
        log(f"{self.puck_name} is rebooting; waiting for it to answer (up to 3 minutes)")
        pause(15)
        for _ in range(33):
            if self.probe([*self.route_opts(), self.puck]):
                log(f"{self.puck_name} is back")
                return
            pause(5)
        die(f"{self.puck_name} didn't answer within 3 minutes: try bin/tpk-ctl {self.puck_name} test in a while")

    # --- its gateways ---

    def cmd_gateway(self, args: List[str]) -> int:
        sub, rest = (args[0], args[1:]) if args else ("list", [])
        if sub == "add":
            return self.cmd_gateway_add(rest[0] if rest else "")
        if sub == "list":
            self.cmd_gateway_list()
            return 0
        if sub == "remove":
            self.cmd_gateway_remove(rest[0] if rest else "")
            return 0
        die(f"tpk-ctl {self.puck_name} gateway add <gateway> | list | remove <gateway>")
        return 2                              # not reached: die stops

    def cmd_gateway_add(self, name: str) -> int:
        """Serve one more gateway. Its settings file is made if missing: a wgt-ctl server of that
        name gets TPK_ROUTING=wgt, ready to go; any other name a tpk file to fill in first.
        Then link, exit and test for that gateway alone."""
        p = self.puck_name
        if not name:
            die(f"tpk-ctl {p} gateway add <gateway>: a wgt-ctl server's name (bin/wgt-ctl list), or a name of your "
                "own for a TPK_ROUTING=tpk gateway")
        self.idsh.gateway_name_ok(name)
        f, example = gateway_file(p, name), os.path.join(self.examples, "puck.gateway.conf.example")
        try:
            listed = name in self.wgt_servers()
        except WgtError:
            listed = False
        if os.path.exists(f):
            log(f"{shown(f)} exists: using it")
        elif self.dry:
            die(f"a dry run doesn't make settings files: make {shown(f)} first (from "
                f"{shown(self.examples)}/puck.gateway.conf.example)")
        elif listed:
            private_dir(os.path.dirname(f))
            with open(example, encoding="utf-8") as t:
                text = "".join(
                    'TPK_ROUTING="wgt"' + line[len('TPK_ROUTING="tpk"'):] if line.startswith('TPK_ROUTING="tpk"')
                    else f'WGT_SERVER="{name}"' + line[len('WGT_SERVER=""'):] if line.startswith('WGT_SERVER=""')
                    else line for line in t)
            write_private(f, text)
            log(f"made {shown(f)}: TPK_ROUTING=wgt, WGT_SERVER={name} (wgt-ctl's server)")
        else:
            private_dir(os.path.dirname(f))
            _copy_private(example, f)
            log(f"made {shown(f)}. {name} isn't in wgt-ctl's list (bin/wgt-ctl list), so it starts as TPK_ROUTING=tpk:")
            log('fill in GATEWAY_SSH, GATEWAY_HOST and CLIENT_IPS (or TPK_ROUTING="wgt" and WGT_SERVER), then run '
                "this again")
            return 0
        self.load_gateway(name)
        self.pick_puck()
        self.cmd_link()
        self.cmd_exit()
        rc = 1 if self.test_gateway() else 0
        log(f"{p} serves {name}: all tests passed" if rc == 0
            else "some tests failed: see the README's Troubleshooting")
        return rc

    def cmd_gateway_list(self) -> None:
        """The gateways the puck serves, from their settings files (test says whether they're up)."""
        names = self.gateways()
        if not names:
            out(f"{self.puck_name} serves no gateway yet: tpk-ctl {self.puck_name} gateway add <gateway>")
            return
        row = "{:<12} {:<8} {:<8} {:<24} {:<15} {:<47} {}"   # ON THE PUCK: four wgpk*_<9 characters>
        out(row.format("GATEWAY", "ROUTING", "STATE", "SERVER", "LINK", "ON THE PUCK", "JUMPS"))
        for v in names:
            line = None
            with self.aside(), open(os.devnull, "w") as hush:
                try:
                    err, sys.stderr = sys.stderr, hush
                    try:
                        self.load_gateway(v, quiet=True)
                    finally:
                        sys.stderr = err
                    g = self.g
                    if g["TPK_ROUTING"] == "wgt":
                        server, jumps = g["WGT_SERVER"], " ".join(self.jump_codes())
                        ifs = f"{self.ids['PK_IF']} {self.rtun_ifs()}"
                    else:
                        server, jumps, ifs = g["GATEWAY_SSH"], "-", self.ids["PK_IF"]
                    linked = bool(self.ids["LINK_NET"])
                    state = self.gateway_state() if linked else "-"
                    line = row.format(v, g["TPK_ROUTING"], state, server, g["TPK_LINK"] or "-",
                                      ifs if linked else "(no link yet)", jumps)
                except Stop:
                    pass
            out(line if line is not None else
                f"{v:<12} (its settings file has a problem: tpk-ctl {self.puck_name}.{v} config)")

    def cmd_gateway_remove(self, name: str) -> None:
        """Stop serving it: its jumps, its link on both ends, then its settings file."""
        if not name:
            die(f"tpk-ctl {self.puck_name} gateway remove <gateway> (its gateways: {' '.join(self.gateways())})")
        self.load_gateway(name)
        self.pick_puck(name)
        self.undo_gateway()
        if self.dry:
            log(f"[dry-run] would remove {shown(self.conf)}")
            return
        os.remove(self.conf)
        log(f"{self.puck_name} no longer serves {name}; removed {shown(self.conf)}")

    # --- the whole puck ---

    def cmd_test(self) -> int:
        rc = 0
        log(f"puck ({self.puck})")
        self.reset_gateway()
        if self.run("puck", "puck.sh", "test")[0]:
            rc = 1
        for v in self.the_gateways():
            self.load_gateway(v)
            if self.test_gateway():
                rc = 1
        if self.dry:
            log("(dry run: nothing was tested)")
        elif rc == 0:
            log("all tests passed")
        else:
            log("some tests failed: see the README's Troubleshooting")
        return rc

    def each_gateway(self, fn, *args) -> None:
        names = self.the_gateways()
        if not names:
            die(f"{self.puck_name} serves no gateway yet: tpk-ctl {self.puck_name} gateway add <gateway>")
        for v in names:
            self.load_gateway(v)
            fn(*args)

    def cmd_all(self) -> int:
        def link_and_exit():
            self.cmd_link()
            self.cmd_exit()
        self.each_gateway(link_and_exit)
        self.reset_gateway()
        self.auto_wifi()
        return self.cmd_test()

    def cmd_undo(self, what: str) -> None:
        """Every gateway's part, then the puck's own (all: cloudflared too). The settings
        files stay, so the steps can build it all again."""
        for v in self.gateways():
            self.load_gateway(v)
            self.undo_gateway()
        self.reset_gateway()
        self.must(self.run("puck", "puck.sh", "undo", what)[0])
