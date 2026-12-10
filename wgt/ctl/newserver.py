"""wgt-ctl init: set up a new server, or adopt one where setup already finished."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Dict, List, Tuple

from .. import store, ui
from ..config import FLEET_SUBNETS_ENV, server_number_word, valid_server_number
from ..const import SET_UP_KEYS
from ..errors import WgtError
from . import fleet_cmds, home, remote, servernums, tunnels
from .remote import out, q


def fleet_subnets() -> List[str]:
    """The client subnets of the servers already listed, so a new
    one is offered the next free subnet instead of a random one (unreachable
    servers are skipped)."""
    used = []
    for s in remote.servers():
        rc, state = remote.ssh(s.target, f"cat {remote.STATE_FILE} 2>/dev/null; true", batch=True, capture=True)
        subnet = store.state_get(state, "WG_SUBNET").strip()
        if rc == 0 and subnet:
            used.append(subnet)
    return used


def cmd_init(argv: List[str]) -> None:
    """Set up a new server (or adopt one already running these tools) and add it to the list."""
    opts, setup_args = _parse_init(argv)
    address, name, target = _ask_identity(opts)
    out.log(f"Connecting to {target}")
    login(target)
    facts = probe(target, address)
    saved = facts.get("saved", "")
    if facts.get("finished") == "1":
        _adopt(name, saved, target, facts.get("link", ""), facts.get("number", ""))
        return
    if saved or facts.get("checkout") == "1":
        out.info("an unfinished setup is there; running it again")
    if remote.dry_run(setup_args):
        out.info("dry run: setup changes nothing, but the checkout it runs from is installed first (git, "
                 f"python3, {remote.DEF_DIR})")
    install_checkout(target, opts["--branch"])
    used = fleet_subnets()
    env = f"{FLEET_SUBNETS_ENV}={q(','.join(used))} " if used else ""
    setup_args, number = _with_number(name, setup_args, facts.get("number", ""))
    out.log(f"Running wgt setup --name {name} on {address}")
    rc, _ = remote.ssh(target, f"{env}{remote.DEF_WGT} setup --name {q(name)} {q(*setup_args)}", tty=True)
    if rc != 0:
        # With its setup flags: a first setup that stopped may not have saved them.
        again = f" -- {q(*setup_args)}" if setup_args else ""
        raise WgtError(f"setup did not finish, so it isn't on the list; fix the cause and re-run: "
                       f"wgt-ctl init --address {address} "
                       f"--name {name} --user {opts['--user']} --branch {opts['--branch']}{again}")
    if remote.dry_run(setup_args):
        # Nothing was set up: listed, it would take the name a real init needs.
        out.info("dry run: not added to the list (run init again without --dry-run)")
        return
    record(name, target)
    if number:
        fleet_cmds.write_servers(servernums.given(fleet_cmds.read_servers(), name, number))
        out.info(f"server number {number}: its devices are 10.9.{number}.<number>")
    # Setup rewrote any configs a re-run found (a machine kept its clients): copies follow.
    tunnels.after(remote.Server(name, target), "setup", setup_args)
    out.info(f"next: wgt-ctl {name} client add <device>   (or add jumps: wgt-ctl {name} jump-add)")


def _with_number(name: str, setup_args: List[str], have: str) -> Tuple[List[str], int]:
    """setup's flags with the new server's number, and that number: one --server-number
    gives (free in the fleet), else one an unfinished setup there already saved, else the next."""
    entries = fleet_cmds.read_servers()
    given = next((a.split("=", 1)[1] for a in setup_args if a.startswith("--server-number=")), "")
    if "--server-number" in setup_args:
        at = setup_args.index("--server-number")
        given = setup_args[at + 1] if at + 1 < len(setup_args) else ""
    if given:
        if not valid_server_number(given):
            raise WgtError(f"--server-number is a number 1-254: '{given}'")
        taken = servernums.holder(entries, int(given), but=name)
        if taken:
            raise WgtError(f"server number {given} is {taken}'s, or was (leave it out: the next free one)")
        return setup_args, int(given)
    number = int(have) if valid_server_number(have) else servernums.next_number(entries)
    return setup_args + ["--server-number", str(number)], number


def _parse_init(argv: List[str]) -> Tuple[Dict[str, str], List[str]]:
    """init's options, and what follows `--` (passed on to wgt setup)."""
    opts, setup_args, _ = remote.parse_opts("init", argv, {"--address": "", "--name": "", "--user": "root",
                                                          "--branch": "main"}, "see: wgt-ctl help")
    return opts, setup_args


def _ask_identity(opts: Dict[str, str]) -> Tuple[str, str, str]:
    """(address, name, ssh target) from the options or asked, all checked."""
    address, name = opts["--address"], opts["--name"]
    if (not address or not name) and not ui.have_tty():
        raise WgtError("init needs --address and --name without a terminal")
    address = address or ui.ask("    Server address (IP or hostname): ")
    if not address:
        raise WgtError("no address")
    name = name or ui.ask("    Server name (e.g. boba): ")
    if not remote.valid_server(name):
        raise WgtError(f"server name must be {remote.SERVER_NAME_RULE}: '{name}'")
    _refuse_listed(name)
    remote.check_branch(opts["--branch"])
    target = f"{opts['--user']}@{address}"
    if not remote.TARGET.match(target):
        raise WgtError(f"bad --user or --address: {target}")
    return address, name, target


def _refuse_listed(name: str) -> None:
    """A name already listed, in any case: on a Mac's file system Boba's
    folders and copies are boba's, and delivery refuses both (tunnels.deliver)."""
    taken = next((s.name for s in remote.servers() if tunnels.same_name(s.name, name)), "")
    if taken:
        raise WgtError(f"'{name}' is already listed" + (f" (as '{taken}')" if taken != name else ""))
    top = home.servers_dir()
    folder = next((f for f in (os.listdir(top) if os.path.isdir(top) else []) if tunnels.same_name(f, name)), name)
    if folder != name:   # one folder on a Mac: its login would list the server as '<folder>'
        raise WgtError(f"{home.shown(home.server_dir(folder))} already exists: name the server '{folder}'")


def login(target: str) -> None:
    """Make sure ssh works without questions: accept the host key once (the
    user compares the fingerprint), and offer to install their SSH key."""
    if remote.can_login(target):
        return
    out.info("If ssh asks about the host key, compare the fingerprint with your provider's")
    out.info("console before answering yes.")
    if subprocess.run(["ssh", *remote.SSH_FIRST_LOGIN_OPTS, target, "true"]).returncode != 0:
        raise WgtError(f"cannot log in to {target}")
    if remote.can_login(target) or not ui.yes("Log in with your SSH key from now on (ssh-copy-id)?", default=True):
        return
    if subprocess.run(["ssh-copy-id", target]).returncode != 0:
        raise WgtError("ssh-copy-id failed")


def probe(target: str, address: str) -> Dict[str, str]:
    """What init needs to know about the server: uid, OS, an existing checkout,
    where its wgt link points (the checkout setup ran from), a saved server name,
    whether setup finished there (SET_UP_KEYS). Refuses non-root logins and
    unsupported systems."""
    rc, text = remote.ssh(target, f"""echo "uid=$(id -u)"
        . /etc/os-release 2>/dev/null && echo "os=$ID $VERSION_ID"
        [ -d {remote.DEF_DIR}/.git ] && echo checkout=1
        [ -L {remote.REMOTE.wgt_link} ] && echo "link=$(readlink -f {remote.REMOTE.wgt_link})"
        cat {remote.STATE_FILE} 2>/dev/null; true""", capture=True)
    if rc != 0:
        raise WgtError(f"cannot reach {target}")
    facts = {k: v for k, v in (line.split("=", 1) for line in text.splitlines() if "=" in line)
             if k in ("uid", "os", "checkout", "link")}
    try:
        facts["number"] = server_number_word(text)
    except WgtError:
        facts["number"] = ""
    if any(store.state_get(text, key) for key in SET_UP_KEYS):
        facts["finished"] = "1"
    if store.state_get(text, "SERVER_NAME"):
        facts["saved"] = store.state_get(text, "SERVER_NAME")
    if facts.get("uid") != "0":
        raise WgtError("log in as root (wgt needs it): --user root")
    osname = facts.get("os", "")
    out.info(f"{address}: {osname or 'unknown OS'}")
    if not re.match(r"^(debian|ubuntu) ", osname):
        raise WgtError(f"unsupported OS '{osname}' (Debian 11+ or Ubuntu 20.04+)")
    return facts


def adopted_checkout(link: str) -> str:
    """The checkout an adopted server runs: its wgt link's target, <checkout>/bin/wgt
    (setup links the checkout it ran from), else the default."""
    if link.endswith("/bin/wgt") and remote.CHECKOUT_DIR.match(link[:-len("/bin/wgt")]):
        return link[:-len("/bin/wgt")]
    return remote.DEF_DIR


def _adopt(name: str, saved: str, target: str, link: str = "", number: str = "") -> None:
    """Setup finished on this server (at any version): record it under its
    saved name and its own checkout, and its own number if it's free; never re-install
    nor renumber (a number for it: wgt-ctl <server> number)."""
    if not remote.valid_server(saved):
        raise WgtError(f"the server's saved name '{saved}' isn't a valid name")
    out.log(f"wireguard-tools is already set up there as '{saved}'")
    if saved != name:
        out.info(f"recording it as '{saved}' (its saved name); rename it with: wgt-ctl {saved} setup --name {name}")
        _refuse_listed(saved)
    checkout = adopted_checkout(link)
    record(saved, target, checkout)
    if number:
        for line in fleet_cmds.reconcile_numbers({saved: number}):
            out.info(line)
    tunnels.after(remote.Server(saved, target, checkout), "setup", [])   # its clients' copies, here too
    out.info(f"update it to this version with: wgt-ctl {saved} pull")


def install_checkout(target: str, branch: str) -> None:
    """git and python3 (if missing) and a checkout of <branch> at remote.DEF_DIR."""
    url, d = remote.repo_url(), remote.DEF_DIR
    out.log(f"Installing git and python3, and cloning {url} ({branch}) to {d}")
    rc, _ = remote.ssh(target, f"""set -e
        export DEBIAN_FRONTEND=noninteractive
        command -v git >/dev/null && command -v python3 >/dev/null \
            || {{ apt-get update -qq && apt-get install -y -qq git python3 >/dev/null; }}
        if [ -d {remote.DEF_DIR}/.git ]; then
            git -C {d} fetch -q && git -C {d} checkout -q {q(branch)} && git -C {d} pull --ff-only -q
        else git clone -q -b {q(branch)} {q(url)} {d}; fi
        git -C {d} log --oneline -1""")
    if rc != 0:
        raise WgtError(f"clone of {url} ({branch}) failed on {target}")


def require_branch(target: str, branch: str) -> None:
    """<branch> can be cloned from <target>. Run before anything is deleted."""
    url = remote.repo_url()
    if remote.ssh(target, f"git ls-remote --exit-code {q(url, branch)} >/dev/null")[0] != 0:
        raise WgtError(f"{target} can't see branch '{branch}' of {url}; nothing has changed")


def record(name: str, target: str, checkout: str = remote.DEF_DIR) -> None:
    """List a server (its login file, with its checkout when not the default), and
    make its (empty) folder for jump files, so wireguard-tunnels knows it exists."""
    remote.write_login(name, target, checkout)
    tunnels.anchor(name)
    out.log(f"Added '{name}' ({target}): {home.shown(home.login_file(name))}")
