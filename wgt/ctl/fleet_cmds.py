"""wgt-ctl's view across servers: every config, each device's static number
(fleet/device-list.json; the decisions are in fleet.py), and each server's number
(fleet/server-list.json; servernums.py)."""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple

from .. import store, ui
from ..config import number_text, valid_server_number
from ..const import DEVICE_CTL_FIRST, DEVICE_DIRECT_LAST, SERVER_FIRST, SERVER_LAST
from ..errors import WgtError
from . import fleet, home, remote, servernums, tunnels
from .remote import out


def cmd_clients() -> None:
    """Every client on every server in one table, then what doesn't line up
    about their static addresses (what it read also updates fleet/device-list.json)."""
    seen: Dict[str, Dict[str, Optional[int]]] = {}
    fmt = "  {:<10} " + ui.CLIENT_FMT
    print("")
    print(fmt.format("SERVER", *ui.CLIENT_HEAD))
    for i, s in enumerate(remote.servers()):
        if i:
            print("")   # a blank line between servers
        rc, o = remote.ssh(s.target, f"{s.wgt} client list --tsv", batch=True, capture=True)
        if rc != 0:
            note = "unreachable" if rc == 255 else f"client list failed: exit {rc}"
            print(f"  {s.name:<10} ({note})")
            continue
        rows = sorted((ui.ClientRow.from_tsv(line) for line in o.splitlines() if line),
                      key=lambda row: store.device_key(row.name))
        # "10.9.<server>.<n>", or "number <n>" from a server with no number of its own.
        seen[s.name] = {store.device_of(row.name): int(re.split(r"[. ]", row.static)[-1]) if row.static else None
                        for row in rows}
        if not rows:
            print(f"  {s.name:<10} (no configs)")
        for row in rows:
            print(fmt.format(s.name, *row.cells()))
    print("")
    entries = refresh_entries(seen, len(seen) == len(remote.servers()))
    print_problems(entries, seen)


def read_entries() -> Dict[str, fleet.Entry]:
    return fleet.parse(store.read_text(home.devices_file()))


def write_entries(entries: Dict[str, fleet.Entry]) -> None:
    remote.write_local(home.devices_file(), fleet.format_entries(entries))


def refresh_entries(seen: fleet.Seen, complete: bool) -> Dict[str, fleet.Entry]:
    """fleet/device-list.json updated with what the servers answered."""
    before = read_entries()
    entries = fleet.merge(before, seen, complete, time.strftime("%Y-%m-%d"))
    if entries != before:
        write_entries(entries)
    return entries


def sweep() -> Tuple[Dict[str, Dict[str, Optional[int]]], List[str]]:
    """Every server's devices and numbers, and the servers that didn't answer."""
    seen: Dict[str, Dict[str, Optional[int]]] = {}
    missed = []
    for s in remote.servers():
        rc, o = remote.ssh(s.target, f"{s.wgt} device list --tsv", batch=True, capture=True)
        if rc != 0:
            missed.append(s.name)
            continue
        seen[s.name] = {}
        for line in o.splitlines():
            device, number = (line.split("\t") + [""])[:2]   # groups may follow: per server, not read here
            if device:
                seen[s.name][device] = int(number) if store.is_uint(number) else None
    return seen, missed


def read_fleet() -> Tuple[Dict[str, Dict[str, Optional[int]]], List[str], Dict[str, fleet.Entry]]:
    """sweep(), and fleet/device-list.json refreshed from it (complete only if every server answered)."""
    seen, missed = sweep()
    return seen, missed, refresh_entries(seen, not missed)


def print_problems(entries: Dict[str, fleet.Entry], seen: fleet.Seen) -> None:
    for line in fleet.problems(entries, seen):
        out.warn(line)


def numbered_add(args: List[str]) -> Tuple[List[str], str]:
    """`client add` words with the device's fleet-wide number, and the device if
    this just gave it a new number (forget_number: a failed add gives it back). A
    server that can't be reached is covered by fleet/device-list.json."""
    device = store.device_of(client_name(args))
    if not device or remote.flag_given(args, "--device-number"):
        return args, ""
    seen, missed, entries = read_fleet()
    if missed:
        out.info(f"not read for the static number (fleet/device-list.json covers them): {', '.join(missed)}")
    known = entries.get(device)
    number = known.number if known else fleet.next_low(entries)
    taken = not known and not remote.dry_run(args)   # a dry run adds nothing: it mustn't use up a number
    if taken:
        entries[device] = fleet.Entry(number)
        write_entries(entries)
    return args + ["--device-number", str(number)], device if taken else ""


def forget_number(device: str) -> None:
    """Numbers are never reused, so one no add took shouldn't stay taken. One a server
    kept stays: an add that failed part way still made a config there, and the number
    handed out again would be another device's on the next server."""
    seen, missed = sweep()
    # A server that didn't answer may hold a config the add made before its ssh dropped.
    if missed or any(device in devices for devices in seen.values()):
        return
    entries = read_entries()
    if entries.pop(device, None):
        write_entries(entries)


def rename_everywhere(args: List[str]) -> int:
    """`all client|device rename <device> <new>`: the whole device, on every server."""
    force = "--force" in args
    passed = [a for a in args if a in remote.YES or a == "--dry-run"]
    words = [a for a in args if a != "--force" and a not in passed]
    if len(words) != 2 or any(w.startswith("-") for w in words):
        raise WgtError("usage: wgt-ctl all device rename <device> <new-device> [--force] [--yes] [--dry-run]")
    old, new = words
    if "." in old or "." in new:
        raise WgtError("all client rename takes device names; a config's way out is per server "
                       "(wgt-ctl <server> client rename <config> <new>)")
    seen, missed = sweep()
    if missed and not force:
        raise WgtError(f"no answer from {', '.join(missed)}: nothing renamed. Run again when they're back, or "
                       "--force and re-run it later to finish")
    clash = [name for name, devices in seen.items() if old in devices and new in devices]
    if clash:
        # A rename that stopped half way there looks the same; only that server can tell and finish it.
        raise WgtError(f"'{new}' already exists next to '{old}' on {', '.join(clash)}: nothing renamed (if a "
                       f"rename stopped half way there: wgt-ctl {clash[0]} device rename {old} {new} --force)")
    # '<new>' elsewhere is an earlier rename being finished only if it has this device's number.
    numbers = {name: {d[name] for d in seen.values() if d.get(name) is not None} for name in (old, new)}
    if numbers[old] and numbers[new] and numbers[old] != numbers[new]:
        raise WgtError(f"'{new}' is another device, with a different number: nothing renamed")
    holders = [s for s in remote.servers() if old in seen.get(s.name, {})]
    if not holders and not any(new in devices for devices in seen.values()):
        raise WgtError(f"no device '{old}' on any server")
    # A rename there that stopped after its last config moved lists '<new>' alone, without
    # a number: '<old>'s line may still hold it, and only --force moves it (or finds nothing to do).
    finishing = {s.name for s in remote.servers()
                 if s not in holders and new in seen.get(s.name, {}) and seen[s.name][new] is None}
    rc = 0
    for s in remote.servers():
        if s not in holders and s.name not in finishing:
            continue
        out.log(s.name)
        words = ["rename", old, new, *(["--force"] if s.name in finishing else []), *passed]
        one = remote.do_wgt(s, ["device", *words])
        if one == 0:
            tunnels.after(s, "device", words)
        rc = one or rc
    entries = read_entries()
    if old in entries and rc == 0 and not remote.dry_run(passed):
        # <old>'s number goes with it, whatever <new>'s line said (no server that answered
        # has another number for <new>: a line here is a removed device's). Kept, it would
        # leave the renamed device unrecorded, and the next add pass the stale number.
        # That removed device's number stays taken, under a name no device can have
        # (no dot): handed out again, an old config for it would reach a new device.
        was = entries.get(new)
        entries[new] = entries.pop(old)
        if was is not None and was.number != entries[new].number:
            keep, n = f"{new}.removed", 1
            while keep in entries:
                n += 1
                keep = f"{new}.removed{n}"
            entries[keep] = fleet.Entry(was.number, was.removed or time.strftime("%Y-%m-%d"))
        write_entries(entries)
    return rc


def cmd_devices(args: List[str]) -> int:
    """wgt-ctl devices [sync | fix <device> <n> | forget <device>]."""
    verb = args[0] if args else "list"
    if verb == "forget" and len(args) == 2:
        return _devices_forget(args[1])
    if verb == "fix" and len(args) == 3 and store.is_uint(args[2]) and store.valid_device_number(int(args[2])):
        return _devices_fix(args[1], int(args[2]))
    if not (verb in ("list", "sync") and len(args) <= 1):
        raise WgtError(f"usage: wgt-ctl devices [sync | fix <device> <number {DEVICE_CTL_FIRST}-{DEVICE_DIRECT_LAST}> "
                       "| forget <device>]")
    seen, missed, entries = read_fleet()
    rc = _devices_sync(entries, seen) if verb == "sync" else 0
    if verb == "sync":
        seen, missed, entries = read_fleet()
    print("")
    print(f"  {'DEVICE':<32} {'NUMBER':<7} SERVERS (on each: 10.9.<server's number>.<number>)")
    for device, e in sorted(entries.items(), key=lambda kv: kv[1].number):
        where = [server for server in sorted(seen) if device in seen[server]]
        print(f"  {device:<32} {e.number:<7} " + (f"removed {e.removed}" if e.removed else " ".join(where)))
    print("")
    print_problems(entries, seen)
    for name in missed:
        out.warn(f"{name} didn't answer")
    return rc


def _devices_sync(entries: Dict[str, fleet.Entry], seen: fleet.Seen) -> int:
    """Give devices without a number theirs, on each server that has them."""
    rc = 0
    for s in remote.servers():
        for device, number in seen.get(s.name, {}).items():
            if number is not None:
                continue
            if device not in entries:
                entries[device] = fleet.Entry(fleet.next_low(entries))
                write_entries(entries)
            rc = remote.do_wgt(s, ["device", "set", device, str(entries[device].number)]) or rc
    return rc


def _devices_fix(device: str, number: int) -> int:
    seen, missed, entries = read_fleet()
    owner = next((d for d, e in entries.items() if e.number == number and d != device), "")
    if owner:
        raise WgtError(f"number {number} belongs to '{owner}' (wgt-ctl devices fix {owner} <another>, or "
                       f"forget it if it's removed)")
    holders = [s for s in remote.servers() if device in seen.get(s.name, {})]
    if not holders:
        raise WgtError(f"no device '{device}' on the servers that answered")
    rc = 0
    for s in holders:
        rc = remote.do_wgt(s, ["device", "set", device, str(number)]) or rc
    if rc == 0:
        entries[device] = fleet.Entry(number)
        write_entries(entries)
    for name in missed:
        out.warn(f"{name} didn't answer: it still has the old number (run this again when it's back)")
    return rc


def _devices_forget(device: str) -> int:
    seen, missed, entries = read_fleet()
    if device not in entries:
        raise WgtError(f"no device '{device}' in {home.shown(home.devices_file())}")
    if any(device in devices for devices in seen.values()):
        raise WgtError(f"'{device}' is still on a server (wgt-ctl <server> client remove <config>)")
    if missed:
        raise WgtError(f"no answer from {', '.join(missed)}, which may still have '{device}'")
    del entries[device]
    write_entries(entries)
    return 0


def client_name(args: List[str]) -> str:
    """The client name in `client add ...` words: the first word after `add` that is
    neither a flag nor a value flag's value (`--warp off par-fr.mac`)."""
    _, rest = remote.subcommand(args)
    return next((a for a in remote.wgt_words(rest) if not a.startswith("-")), "")


# --- server numbers (fleet/server-list.json) ---

def read_servers() -> Dict[str, servernums.Entry]:
    return servernums.parse(store.read_text(home.servers_file()))


def write_servers(entries: Dict[str, servernums.Entry]) -> None:
    remote.write_local(home.servers_file(), servernums.format_entries(entries))


def reconcile_numbers(seen: Dict[str, str]) -> List[str]:
    """The servers' own numbers (<seen>: server -> number word) against the fleet's:
    free ones adopted (written), and what doesn't line up."""
    before = read_servers()
    entries, notes = servernums.reconcile(before, seen)
    if entries != before:
        write_servers(entries)
    return notes


def _server_word(s: remote.Server) -> str:
    rc, o = remote.ssh(s.target, f"{s.wgt} number --tsv", batch=True, capture=True)
    word = o.strip().splitlines()[-1] if o.strip() else ""
    if rc != 0 or not word:
        raise WgtError(f"can't read {s.name}'s number" + (" (unreachable)" if rc == 255 else f": {o.strip()}"))
    return word


def do_number(s: remote.Server, args: List[str]) -> int:
    """`wgt-ctl <server> number [<n>]`: give one server its number, or change it. With no
    <n>: the fleet's for it, else its own (adopted, if free), else the next free. Its next
    apply (wgt number there runs setup) moves it to 10.9.<n>.0/24, and its configs, whose
    header changes, are copied here. Never several servers at once."""
    passed = [a for a in args if a in remote.YES or a == "--dry-run"]
    words = [a for a in args if a not in passed]
    usage = f"usage: wgt-ctl <server> number [<{SERVER_FIRST}-{SERVER_LAST}>] [--yes] [--dry-run]"
    if len(words) > 1 or (words and not valid_server_number(words[0])):
        raise WgtError(usage)
    have = _server_word(s)
    entries = read_servers()
    e = entries.get(s.name)
    if words:
        want = int(words[0])
        taken = servernums.holder(entries, want, but=s.name)
        if taken:
            raise WgtError(f"number {want} is {taken}'s, or was: wgt-ctl gives each number once "
                           f"(wgt-ctl {s.name} number: the next free one)")
    elif e is not None:
        want = e.number
    elif valid_server_number(have) and not servernums.holder(entries, int(have)):
        want = int(have)
    else:
        want = servernums.next_number(entries)
    if have == str(want):
        out.info(f"{s.name}: server number {number_text(have)}")
        if (e is None or e.number != want) and not remote.dry_run(passed):
            write_servers(servernums.given(entries, s.name, want))
            out.info(f"recorded in {home.shown(home.servers_file())}")
        return 0
    out.info(f"{s.name}: server number {number_text(have)} -> {number_text(str(want))}")
    rc = remote.do_wgt(s, ["number", str(want), *passed])
    if rc != 0 or remote.dry_run(passed):
        return rc
    write_servers(servernums.given(read_servers(), s.name, want))
    try:
        tunnels.deliver(s)   # every config's "# device-network:" changed
    except (WgtError, OSError) as err:
        out.warn(f"{s.name}: configs not delivered to {home.shown(home.root())}: {err} (wgt-ctl {s.name} sync retries)")
    return 0


def forget_server_number(name: str) -> None:
    """`wgt-ctl remove`: its number stays taken (marked removed), never given again."""
    entries = read_servers()
    e = entries.get(name)
    if e is not None and not e.removed:
        e.removed = time.strftime("%Y-%m-%d")
        write_servers(entries)
