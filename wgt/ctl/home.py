"""~/wg-tunnels ($WG_CONFIG_HOME): everything this machine keeps about its servers,
their devices and the pucks, shared with wireguard-tunnels. Nothing private is
kept in the checkout. Folders are 0700, files 0600.

  devices/<device>/config/           client configs as the servers issued them (tunnels.py)
  fleet/servers/<server>/login       how wgt-ctl reaches it: "user@host [/checkout/dir]"
  fleet/servers/<server>/backups/    archives fetched by backup and move (private keys)
  fleet/servers/<server>/carriers/   jump files staged for it (tunnels.py, jumpfiles.py)
  fleet/device-list.json             each device's static number, fleet-wide (fleet.py)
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
import os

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


def wifi_example(repo: str) -> str:
    """The Wi-Fi list's example in that checkout: what tpk-ctl and wrt-ctl new --wifi copy."""
    return os.path.join(repo, "appliances", "wifi.conf.example")


def appliances_dir() -> str:
    """Hardware you own and place: one folder each, named for the box, its roles inside."""
    return os.path.join(root(), "fleet", "appliances")


def appliance_dir(name: str) -> str:
    return os.path.join(appliances_dir(), name)


def appliance_wifi(name: str) -> str:
    """The box's Wi-Fi list: one, whichever tool syncs it."""
    return os.path.join(appliance_dir(name), "wifi.conf")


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


# --- the move from fleet/pucks/ and fleet/openwrt/ (before 2026-11-28) ---

_OLD = (("pucks", "puck"), ("openwrt", "router"))


def migrate_appliances() -> list:
    """fleet/pucks/<p>/ -> fleet/appliances/<p>/puck/, fleet/openwrt/<r>/ ->
    fleet/appliances/<r>/router/, each wifi.conf -> fleet/appliances/<name>/wifi.conf
    (a box in both: one list, the networks of both, the first's password where they
    differ, the other's kept as wifi.conf.<role>-was). Never overwrites a file; an old
    folder goes once it's empty. What it did, as lines to show."""
    said = []
    for old, role in _OLD:
        top = os.path.join(root(), "fleet", old)
        if not os.path.isdir(top):
            continue
        for name in sorted(os.listdir(top)):
            src = os.path.join(top, name)
            if name.startswith(".") or not os.path.isdir(src):
                continue
            dest = os.path.join(appliance_dir(name), role)
            make_dir(dest)
            for entry in sorted(os.listdir(src)):
                here = os.path.join(src, entry)
                if entry == "wifi.conf":
                    said.extend(_merge_wifi(here, appliance_wifi(name), role))
                    continue
                there = os.path.join(dest, entry)
                if os.path.lexists(there):
                    said.append(f"left {here}: {there} is there already")
                    continue
                os.rename(here, there)
            try:
                os.rmdir(src)
                said.append(f"moved fleet/{old}/{name}/ to fleet/appliances/{name}/ ({role})")
            except OSError:
                said.append(f"fleet/{old}/{name}/ isn't empty: see what's left there")
        for leftover in ("README.md",):
            if os.path.exists(os.path.join(top, leftover)) and len(os.listdir(top)) == 1:
                os.remove(os.path.join(top, leftover))
        with contextlib.suppress(OSError):
            os.rmdir(top)                # only once it's empty
    for name in os.listdir(appliances_dir()) if os.path.isdir(appliances_dir()) else []:
        for d in (puck_dir(name), router_dir(name)):
            if os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)          # a role folder the move made but nothing went in (only a wifi.conf)
    return said


def _networks(text: str) -> list:
    return [line for line in text.split("\n") if line and not line.startswith("#") and "::" in line]


def _merge_wifi(src: str, dest: str, role: str) -> list:
    with open(src, encoding="utf-8") as f:
        new = f.read()
    if not os.path.exists(dest):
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
        said.append(f"{dest}: added {', '.join(n.split('::', 1)[0] for n in add)} from the {role}'s list")
    if differ:
        kept = f"{dest}.{role}-was"
        os.rename(src, kept)
        os.chmod(kept, 0o600)
        said.append(f"{dest}: {', '.join(differ)} had another password in the {role}'s list, kept as {kept}")
    else:
        os.remove(src)
    return said


README = "README-tools.md"
_READMES = {"devices": "devices.md", "fleet": "fleet.md"}     # in readmes/, beside this file


def write_readmes() -> None:
    """devices/ and fleet/, where they exist, get README-tools.md if they have none
    (one already there is kept, edited or not)."""
    for folder, template in _READMES.items():
        d = os.path.join(root(), folder)
        path = os.path.join(d, README)
        if os.path.isdir(d) and not os.path.lexists(path):
            with open(os.path.join(os.path.dirname(__file__), "readmes", template), encoding="utf-8") as f:
                text = f.read()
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
