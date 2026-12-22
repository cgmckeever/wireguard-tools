"""The puck's own commands (new, config, ssh-config, init, wifi, ssh, reboot,
shutdown), the ones about its gateways (gateway add|list|remove), and the ones
about everything (test, all, undo)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import List, Tuple

from ..ctl import appliance, applwifi, home, pucknet
from ..errors import WgtError
from .core import (
    PROG,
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
    read_settings,
    result,
    save_setting,
    shown,
    tty_line,
    wifi_file,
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
        name = tty_line("Name for the new puck (a-z, 0-9 and -, starting with a letter; over 10 characters, "
                        "it's asked for a shorter one too): ")
    if not home.box_name_ok(name):
        die(f"a box's name is up to 32 of a-z, 0-9 and -, starting with a letter (got: {name})")
    if is_command(name) or name in ("help", "list", "menu"):
        die(f"'{name}' is a command word: pick another name")
    f, w = puck_file(name), wifi_file(name)
    if os.path.exists(f):
        die(f"{shown(f)} already exists")
    session.puck_name, session.puck_conf = name, f
    short = session.puck_short("", new=True, save=False)
    if session.dry:
        log(f"[dry-run] would make {shown(f)}" + (f" and {shown(w)}" if wifi else "")
            + (f", PUCK_NAME=\"{short}\" in it" if short != name else ""))
        return
    try:
        home.make_dir(os.path.dirname(f))
    except WgtError as e:
        raise Stop(1, f"tpk-ctl: {e}") from None
    _copy_private(os.path.join(session.examples, "puck.conf.example"), f)
    if short != name:
        save_setting(f, "PUCK_NAME", short)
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
                self.extra["WIFI_LIST"] = applwifi.wifi_list(self)   # with no uplink yet, init joins its first network
            except (Stop, ValueError) as e:              # ValueError: a list that isn't UTF-8
                log(f"the Wi-Fi list can't be used for init ({getattr(e, 'text', e)}): init goes on without it")
        self.must(self.run("puck", "puck.sh", "init", self.puck_name)[0])   # an OpenWrt puck takes it as its hostname
        self.extra["WIFI_LIST"] = ""
        self.extra["CF_TOKEN"] = ""
        self.pucknet_run()      # every box has pucknet from the start, a puck too
        if not self.dry:
            appliance.note_setup(self.puck_name)

    def cmd_update(self) -> None:
        """tunnel-puck's own files on the puck, as this checkout has them, with or without a
        gateway (link and exit place them too, but only for one). No packages, links or
        settings; pucknet only where the puck has it already."""
        self.install_exit_script()
        self.must(self.run("puck", "puck.sh", "update")[0])
        self.note_code("update")
        if pucknet.reach_address(self.puck_name):
            self.pucknet_run()
        else:
            log(f"no pucknet on {self.puck_name} yet: tpk-ctl {self.puck_name} pucknet sets it up")

    # --- Wi-Fi ---

    # --- the box, as the shared Wi-Fi and access-point commands see it (wgt/ctl/applwifi.py) ---

    def box_name(self) -> str:
        return self.puck_name

    def box_kind(self) -> str:
        return "puck"

    def box_step(self, step: str, *args: str, capture: bool = False) -> Tuple[int, str]:
        return self.run("puck", "puck.sh", step, *args, capture=capture)

    def box_takes_over(self) -> bool:
        return self.puck_target() == "openwrt"

    def example(self, name: str) -> str:
        return os.path.join(self.repo, "appliances", f"{name}.example")

    def cmd_wifi(self, args: List[str]) -> None:
        """The puck's Wi-Fi (its saved networks, through puck.sh). Nothing else is installed or
        rewritten here: the exit script, port helper and LuCI page are link's and exit's.
        Without them (a puck not linked yet), its uplink shows as none."""
        applwifi.cmd_wifi(self, args)

    def cmd_ap(self, args: List[str]) -> None:
        """The Wi-Fi the puck broadcasts (OpenWrt; a Pi's step says it can't)."""
        applwifi.cmd_ap(self, args)

    def cmd_dns(self, args: List[str]) -> None:
        """Puck DNS (OpenWrt): on, the puck answers what the jumps' devices ask through an
        internet jump (so they work where the network blocks outside DNS); off, it goes out as
        the device asked; no argument shows which."""
        if len(args) > 1 or (args and args[0] not in ("on", "off")):
            die(f"tpk-ctl {self.puck_name} dns [on|off]")
        said = self.run("puck", "puck.sh", "jump-dns", *args, capture=True)
        self.must(said[0])
        out(f"{self.puck_name}: Puck DNS " + {
            "on": "on: devices use the puck's DNS (its network's)",
            "off": "off: devices use their own DNS, which some networks block",
        }.get(result("DNS", said[1]), "unknown"))

    def cmd_https(self, args: List[str]) -> None:
        """HTTPS for the puck's web page (OpenWrt; a Pi's step says it has none)."""
        applwifi.cmd_https(self, args)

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
            try:
                log(f"noted in {shown(appliance.update_readme(self.puck_name, found, 'tpk-ctl check'))}")
            except WgtError as e:
                log(f"WARN: {e}")

    def cmd_port(self, args: List[str]) -> None:
        """The box's ethernet port (applwifi.cmd_port, wrt-ctl's too); moved to the uplink,
        the puck may answer only through a gateway's link next time."""
        if applwifi.cmd_port(self, args) and self.puck_route == "lan":
            log(f"{self.puck_name} may now answer only through a gateway's link: tpk-ctl finds it there next time")

    def cmd_lan(self, args: List[str]) -> None:
        """The box's own LAN address (applwifi.cmd_lan, wrt-ctl's too); puck.conf's SSH_LAN
        follows it, so tpk-ctl finds the puck there next time."""
        applwifi.cmd_lan(self, args)

    def pucknet_run(self) -> None:
        """pucknet on the puck (puck.sh's pucknet step: openwrt-lib.sh's owrt_pucknet, or the
        Pi's): its slot (given now if it has none; a Pi's LAN isn't its own, so no map), the
        helper, then its keys and the peers file on stdin (rule 6)."""
        if self.dry:
            log(f"[dry-run] pucknet: {self.puck_name}'s slot from {shown(home.pucknet_file())}, the helper, "
                "puck.sh pucknet")
            return
        has_map = self.puck_target() == "openwrt"
        fleet, _, notes = pucknet.slot_for(self.puck_name, has_map, time.strftime("%Y-%m-%d"))
        for n in notes:
            log(n)
        self.place(os.path.join(self.repo, *pucknet.HELPER), pucknet.HELPER_PATH, "755")
        sent = pucknet.settings(fleet, self.puck_name, self.repo)
        self.extra.update(sent)
        try:
            self.must(self.run("puck", "puck.sh", "pucknet")[0])
        finally:
            for k in sent:
                self.extra.pop(k, None)

    def cmd_pucknet(self, args: List[str]) -> None:
        pucknet.command(self.puck_name, args, PROG, self.pucknet_run, time.strftime("%Y-%m-%d"))

    def auto_wifi(self) -> None:
        """In all: the puck's Wi-Fi follows its list when there is one; with none, it stays."""
        w = wifi_file(self.puck_name)
        if os.path.exists(w) and not applwifi.wifi_list(self).strip():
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
        says nothing; a reboot then waits for the puck, on a new boot: the old one can still
        answer for half a minute while it shuts down."""
        asking = what == "shutdown" and not self.dry and os.environ.get("TPK_YES") != "1"
        if asking and not ask_yes(f"Power off {self.puck_name}? Away from home, someone must unplug and replug "
                                  "it to bring it back."):
            die("stopped; the puck is still on")
        verb = "reboot" if what == "reboot" else "poweroff"
        if self.dry:
            log(f"[dry-run] on {self.puck}: {verb}")
            return
        from .reach import AS_ROOT
        before = self.boot_id() if what == "reboot" else ""
        self.to("puck", f"{AS_ROOT} {verb}", quiet_err=True)         # reboot(8), poweroff(8): systemd's and BusyBox's
        if what == "shutdown":
            log(f"{self.puck_name} is shutting down: unplug it once its activity light has stopped (about 10 seconds)")
            return
        log(f"{self.puck_name} is rebooting; waiting for it to answer (a small router takes 3 to 4 minutes)")
        pause(15)
        for _ in range(45):
            if self.boot_id() not in ("", before):
                log(f"{self.puck_name} is back")
                return
            pause(5)
        die(f"{self.puck_name} hasn't come back from its reboot yet: try bin/tpk-ctl {self.puck_name} test in a while")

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
        self.pucknet_run()
        return self.cmd_test()

    def cmd_undo(self, what: str) -> None:
        """Every gateway's part, then the puck's own (all: cloudflared too). The settings
        files stay, so the steps can build it all again."""
        for v in self.gateways():
            self.load_gateway(v)
            self.undo_gateway()
        self.reset_gateway()
        self.must(self.run("puck", "puck.sh", "undo", what)[0])
        if not self.dry:
            appliance.forget_code(self.puck_name, "puck")
