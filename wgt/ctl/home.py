"""~/wg-tunnels ($WG_CONFIG_HOME): everything this machine keeps about its servers,
their devices and the pucks, shared with wireguard-tunnels. Nothing private is
kept in the checkout. Folders are 0700, files 0600.

  devices/<device>/config/           client configs as the servers issued them (tunnels.py)
    backups/                         the .bak copies delivery keeps (tunnels.bak_path)
  fleet/servers/<server>/login       how wgt-ctl reaches it: "user@host [/checkout/dir]"
  fleet/servers/<server>/backups/    archives fetched by backup and move (private keys)
  fleet/servers/<server>/carriers/   jump files staged for it (tunnels.py, jumpfiles.py)
  fleet/device-list.json             each device's static number, fleet-wide (fleet.py)
  fleet/server-list.json             each server's number, its device network 10.9.<n>.0/24 (servernums.py)
  fleet/pucknet.json                 pucknet's secret (never leaves here) and each box's slot (pucknet.py)
  fleet/appliances/<name>/           hardware you own and place, by its roles:
      README.md                      people's notes; the tools keep one marked block (appliance.py)
      wifi.conf                      its Wi-Fi, whatever its roles
      router/router.conf, backups/   it routes its LAN through WireGuard (wrt-ctl; its tunnels
                                     are devices/<name>/config/)
      puck/puck.conf, gateways/      it's a tunnel-puck (tpk-ctl)

A server is listed when its folder has a login file; wireguard-tunnels' nord.sh
offers the same servers. devices/ and fleet/ each get a README-tools.md saying
what wireguard-tools keeps there (wireguard-tunnels writes its own
README-tunnels.md in devices/).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re

from ..errors import WgtError


def root() -> str:
    """$WG_CONFIG_HOME as written (as wireguard-tunnels reads it), else ~/wg-tunnels. An
    absolute path only: a relative one (or a "~" the shell didn't expand) would put
    configs, private keys and all, under wherever wgt-ctl runs, a checkout say."""
    path = os.environ.get("WG_CONFIG_HOME") or os.path.expanduser("~/wg-tunnels")
    if not os.path.isabs(path):
        raise WgtError(f"WG_CONFIG_HOME must be an absolute path, not '{path}'")
    return path


def devices_dir() -> str:
    return os.path.join(root(), "devices")


def config_dir(device: str) -> str:
    return os.path.join(devices_dir(), device, "config")


def servers_dir() -> str:
    return os.path.join(root(), "fleet", "servers")


def server_dir(server: str) -> str:
    return os.path.join(servers_dir(), server)


def login_file(server: str) -> str:
    return os.path.join(server_dir(server), "login")


def backups_dir(server: str) -> str:
    return os.path.join(server_dir(server), "backups")


def carriers_dir(server: str) -> str:
    """Where <server>'s jump files wait to be pushed."""
    return os.path.join(server_dir(server), "carriers")


def devices_file() -> str:
    return os.path.join(root(), "fleet", "device-list.json")


def servers_file() -> str:
    return os.path.join(root(), "fleet", "server-list.json")


def pucknet_file() -> str:
    return os.path.join(root(), "fleet", "pucknet.json")


def wifi_example(repo: str) -> str:
    """The Wi-Fi list's example in that checkout: what tpk-ctl and wrt-ctl new --wifi copy."""
    return os.path.join(repo, "appliances", "wifi.conf.example")


def appliances_dir() -> str:
    """Hardware you own and place: one folder each, named for the box, its roles inside."""
    return os.path.join(root(), "fleet", "appliances")


def box_name_ok(name: str) -> bool:
    """A box's name (its fleet/appliances/ folder, and as a router its device's): up to 32
    of a-z, 0-9 and -, starting with a letter. As a puck it may go by a shorter one on its
    links (puck.conf's PUCK_NAME, tpk-ctl)."""
    return re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name) is not None


def appliance_dir(name: str) -> str:
    return os.path.join(appliances_dir(), name)


def appliance_wifi(name: str) -> str:
    """The box's Wi-Fi list: one, whichever tool syncs it."""
    return os.path.join(appliance_dir(name), "wifi.conf")


def appliance_ap(name: str) -> str:
    """The Wi-Fi networks the box broadcasts (its access points): one list, whichever tool syncs it."""
    return os.path.join(appliance_dir(name), "ap.conf")


def appliance_log(name: str) -> str:
    """The box's logs as fetched (wrt-ctl log): <name>.<YYYYmmdd-HHMMSS>.log, the newest few."""
    return os.path.join(appliance_dir(name), "log")


def puck_dir(name: str) -> str:
    """tpk-ctl's settings when the box is a tunnel-puck: puck.conf, gateways/."""
    return os.path.join(appliance_dir(name), "puck")


def router_dir(name: str) -> str:
    """wrt-ctl's settings when the box routes its LAN through WireGuard: router.conf, backups/."""
    return os.path.join(appliance_dir(name), "router")


def with_role(role: str) -> list:
    """The appliances with that role ("puck": a puck.conf; "router": a router.conf), by name."""
    conf = {"puck": "puck.conf", "router": "router.conf"}[role]
    try:
        names = os.listdir(appliances_dir())
    except OSError:
        return []
    return sorted(n for n in names if not n.startswith(".")
                  and os.path.exists(os.path.join(appliances_dir(), n, role, conf)))


def linked_pucks(server: str) -> list:
    """The pucks with a link to that wgt-ctl server, as (puck, gateway) pairs, by puck name:
    each fleet/appliances/<puck>/puck/gateways/<gateway>.conf whose WGT_SERVER is <server>
    (or, with none set, whose gateway is named <server>). A move or rebuild of that server
    leaves their links dark until each is re-linked (tpk-ctl <puck>.<gateway> link)."""
    import re
    found = []
    for puck in with_role("puck"):
        gws = os.path.join(puck_dir(puck), "gateways")
        try:
            names = sorted(n for n in os.listdir(gws) if n.endswith(".conf"))
        except OSError:
            continue
        for n in names:
            gateway = n[:-len(".conf")]
            try:
                with open(os.path.join(gws, n), encoding="utf-8") as f:
                    m = re.search(r'^\s*WGT_SERVER="?([^"\s#]*)', f.read(), re.M)
            except OSError:
                continue
            if (m.group(1) if m and m.group(1) else gateway) == server:
                found.append((puck, gateway))
    return found


# --- the move from fleet/pucks/ and fleet/openwrt/ (before 2026-11-28) ---

_OLD = (("pucks", "puck"), ("openwrt", "router"))
_IGNORED = (".DS_Store",)                    # left behind in an old folder by the Mac


def _rel(path: str) -> str:
    return os.path.relpath(path, root())


def _private(path: str) -> None:
    """A moved folder 0700 and its files 0600, as everything in the store is."""
    if os.path.isdir(path) and not os.path.islink(path):
        os.chmod(path, 0o700)
        for d, dirs, files in os.walk(path):
            for n in dirs:
                if not os.path.islink(os.path.join(d, n)):
                    os.chmod(os.path.join(d, n), 0o700)
            for n in files:
                if not os.path.islink(os.path.join(d, n)):
                    os.chmod(os.path.join(d, n), 0o600)
    elif os.path.isfile(path) and not os.path.islink(path):
        os.chmod(path, 0o600)


def _free(path: str) -> str:
    """<path>, or <path>.<n> for the first n not taken: never over an existing file."""
    if not os.path.lexists(path):
        return path
    n = 2
    while os.path.lexists(f"{path}.{n}"):
        n += 1
    return f"{path}.{n}"


def migrate_appliances(dry: bool = False) -> list:
    """fleet/pucks/<p>/ -> fleet/appliances/<p>/puck/, fleet/openwrt/<r>/ ->
    fleet/appliances/<r>/router/, each wifi.conf -> fleet/appliances/<name>/wifi.conf
    (a box in both: one list, the networks of both; where a password differs the
    first's is kept and the other list kept as wifi.conf.<role>-was). Never overwrites,
    never follows a symlink (one is left where it is, said), and a box that can't be
    moved is said and left, the others moved. Old folders go once empty. dry: only say.
    One-shot and single-user: it isn't locked, so two tools started at the same moment
    could race between a move's check that nothing is there and its rename. Not worth a
    lock: it runs once per store, and the tools are run by hand.
    What it did, as lines to show."""
    said: list = []
    tops = [(os.path.join(root(), "fleet", old), old, role) for old, role in _OLD]
    if not any(os.path.isdir(t) and not os.path.islink(t) for t, _, _ in tops):
        return said
    for top, old, role in tops:
        if not os.path.isdir(top) or os.path.islink(top):
            continue
        for name in sorted(os.listdir(top)):
            src = os.path.join(top, name)
            if name.startswith(".") or name in _IGNORED:
                continue
            if name == "README.md" and os.path.isfile(src) and not os.path.islink(src):
                # Not ours (no tool wrote one there): the person's notes, kept beside the boxes.
                kept = _free(os.path.join(appliances_dir(), f"README-{old}.md"))
                if dry:
                    said.append(f"[dry-run] would move fleet/{old}/README.md to {_rel(kept)}")
                else:
                    make_dir(appliances_dir())
                    os.rename(src, kept)
                    said.append(f"moved fleet/{old}/README.md to {_rel(kept)}")
                continue
            if os.path.islink(src) or not os.path.isdir(src):
                said.append(f"left {_rel(src)}: not a folder (a symlink, or a file): move it by hand")
                continue
            if dry:
                said.append(f"[dry-run] would move fleet/{old}/{name}/ to fleet/appliances/{name}/ ({role})")
                continue
            try:
                said.extend(_move_box(src, name, role, old))
            except (OSError, ValueError) as e:        # ValueError: a wifi.conf that isn't UTF-8
                said.append(f"couldn't move fleet/{old}/{name}/ ({e}): left as it is")
        if not dry:
            for n in _IGNORED:
                if os.path.isfile(os.path.join(top, n)) and set(os.listdir(top)) <= set(_IGNORED):
                    os.remove(os.path.join(top, n))
            with contextlib.suppress(OSError):
                os.rmdir(top)                # only once it's empty
    return said


def _move_box(src: str, name: str, role: str, old: str) -> list:
    said = []
    dest = os.path.join(appliance_dir(name), role)
    made = not os.path.exists(dest)
    make_dir(dest)
    moved = 0
    # The Wi-Fi list first: one that can't be read stops this box before anything moved.
    for entry in sorted(os.listdir(src), key=lambda e: (e != "wifi.conf", e)):
        here = os.path.join(src, entry)
        if entry == ".DS_Store":
            os.remove(here)
            continue
        if os.path.islink(here):
            said.append(f"left {_rel(here)}: a symlink")
            continue
        if entry == "wifi.conf":
            said.extend(_merge_wifi(here, appliance_wifi(name), role))
            continue
        there = os.path.join(dest, entry)
        if os.path.lexists(there):
            said.append(f"left {_rel(here)}: {_rel(there)} is there already")
            continue
        os.rename(here, there)
        _private(there)
        moved += 1
    if made and not moved and not os.listdir(dest):
        os.rmdir(dest)                        # nothing of that role (only a wifi.conf)
    try:
        os.rmdir(src)
        said.append(f"moved fleet/{old}/{name}/ to fleet/appliances/{name}/ ({role})")
    except OSError:
        said.append(f"fleet/{old}/{name}/ still has files (see above): move them by hand")
    return said


def _networks(text: str) -> list:
    return [line for line in text.split("\n") if line and not line.startswith("#") and "::" in line]


def _merge_wifi(src: str, dest: str, role: str) -> list:
    if not os.path.isfile(src):
        return [f"left {_rel(src)}: not a file"]
    with open(src, encoding="utf-8") as f:
        new = f.read()
    if not os.path.lexists(dest):
        os.rename(src, dest)
        os.chmod(dest, 0o600)
        return []
    with open(dest, encoding="utf-8") as f:
        have = f.read()
    names = {line.split("::", 1)[0]: line for line in _networks(have)}
    add, differ = [], []
    for line in _networks(new):
        name = line.split("::", 1)[0]
        if name not in names:
            add.append(line)
        elif names[name] != line:
            differ.append(name)
    said = []
    if add:
        with open(dest, "a", encoding="utf-8") as f:
            f.write(("" if have.endswith("\n") else "\n") + "\n".join(add) + "\n")
        said.append(f"{_rel(dest)}: added {', '.join(n.split('::', 1)[0] for n in add)} from the {role}'s list")
    if differ:                              # a password of its own: that list kept beside
        kept = _free(f"{dest}.{role}-was")
        os.rename(src, kept)
        os.chmod(kept, 0o600)
        said.append(f"{_rel(dest)}: {', '.join(differ)} had another password in the {role}'s list, "
                    f"kept as {_rel(kept)}")
    else:
        os.remove(src)
    return said


README = "README-tools.md"
_READMES = {"devices": "devices.md", "fleet": "fleet.md"}     # in readmes/, beside this file


# Earlier versions of the templates (sha256): a README-tools.md that's still one of them,
# unedited, is replaced by the current one; one the person changed is kept.
_OLD_READMES = {
    "devices": {
        "bac496eecbb49e33a0684367386af9a1c0f3a274868bc1bd9e4da37860797a8a",
        "5b9ae20cafd85da87e180eb7bf751859477eff0ac6723cfa51b898b9f4c1281a",
    },
    "fleet": {
        "f5f6a29d0d480cdf7244c9049630effaefc4b4d38ecbf33a1a895885a90857ff",
        "a9e400f5bad187f413162ee8545bf363bc748d20fbaa244b0d38364f3e019c1a",
        "7eead2364a43dd3424b16b351273c6afe55919d9b6c911f0c3b69bc41e09bc6f",
        "04d652860f77e79673bd249e1cf50aca5bdef62ab1a09449f2a46599ef27117a",
        "2279cd1e23fa29a5776e2dd73cb1caefbc93d3e6240313eff55763031c69a52d",
        "f91a25d8b9d70ad1ab7d0739068e14c846d7c5bb9cfa5b3fa3fded35b6c2969c",
        "fd157e8ae6049a5369889c64f9515e523ea591370640e3417eabbaa73af528ab",
        "d81db032e35d8081aeabc147bb6ad9f226028720b5ba908258abd01a0e1a75f2",
        "1d8d42d9edbaa27b98119012fc90f733bdb44aacc99c3b7297ed07065befe9d7",
        "221e38538ad951abdb1bd55cd47cd1e8b180d1465837612b8208abe07f746fb1",
        "9667195a59aadb167b696d2b14730d99501ef9e4605f77e5824136190bd6dce6",
    },
}


def write_readmes() -> None:
    """devices/ and fleet/, where they exist, get README-tools.md if they have none. One
    already there is kept, unless it's an earlier template unedited (_OLD_READMES): then
    it becomes the current one."""
    for folder, template in _READMES.items():
        d = os.path.join(root(), folder)
        path = os.path.join(d, README)
        if not os.path.isdir(d) or os.path.islink(path):
            continue
        with open(os.path.join(os.path.dirname(__file__), "readmes", template), encoding="utf-8") as f:
            text = f.read()
        if os.path.lexists(path):
            with open(path, "rb") as f:
                have = hashlib.sha256(f.read()).hexdigest()
            if have not in _OLD_READMES.get(folder, set()):
                continue
            if os.path.lexists(path + ".new"):
                os.remove(path + ".new")
            fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
            os.replace(path + ".new", path)
            continue
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)


def make_dir(path: str) -> str:
    """<path> and any missing folders up from it to the root, each 0700; then the
    READMEs (write_readmes)."""
    top = root()
    todo = []
    d = path
    while not os.path.isdir(d):
        todo.append(d)
        if d == top or os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    for d in reversed(todo):
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o700)
    write_readmes()
    return path


def shown(path: str) -> str:
    """A path as people read it: under ~ when it is."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path
