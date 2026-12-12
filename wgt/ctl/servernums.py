"""fleet/server-list.json: each server's number, as wgt-ctl gave or adopted it. A server's
number S makes its device network 10.9.S.0/24 (config.Config.device_net). The servers hold
the numbers that count (SERVER_NUMBER in their state file); this is wgt-ctl's record of
them, so a number is never handed out twice. Pure: no ssh, no files.

  {
    "bossk": {"number": 1},
    "dengar": {"number": 4, "was": [2]},              renumbered: 2 stays taken
    "lando": {"number": 3, "removed": "2026-12-01"}   torn down that day: 3 stays taken
  }

Numbers count up from 1, the lowest never held first, and are never given to another server, even once a server is
gone or renumbered (as device numbers already work): an old ssh config or a device's
firewall rule naming 10.9.S.x can't reach a new server by accident. A server numbered
on its own (`wgt number`, or `setup --server-number`) is adopted when wgt-ctl meets it,
unless the number is already taken: then it's reported, and left to you. A server set
up before numbers (config.OLD_NUMBER, on 8 until it gets one) has none: it is never
adopted, nor counted as a clash."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

from ..config import number_of, valid_server_number
from ..const import NO_NUMBER, OLD_NUMBER, OLD_SERVER, SERVER_FIRST, SERVER_LAST
from ..errors import WgtError

NAME = "fleet/server-list.json"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class Entry:
    number: int
    was: List[int] = field(default_factory=list)   # numbers it had before: still taken
    removed: str = ""                               # the day `wgt-ctl remove` tore it down


def _number(v: object) -> bool:
    return type(v) is int and SERVER_FIRST <= v <= SERVER_LAST   # type: ignore[operator]


def _good_entry(server: str, v: object) -> bool:
    if not server or not isinstance(v, dict) or set(v) - {"number", "was", "removed"}:
        return False
    was, removed = v.get("was", []), v.get("removed", "")
    return (_number(v.get("number")) and isinstance(was, list) and all(_number(n) for n in was)
            and isinstance(removed, str) and (removed == "" or bool(DATE.fullmatch(removed))))


def parse(text: Optional[str]) -> Dict[str, Entry]:
    if not text or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise WgtError(f"{NAME}: not JSON ({e})") from None
    if not isinstance(data, dict):
        raise WgtError(f"{NAME}: want an object of servers")
    out: Dict[str, Entry] = {}
    for server, v in data.items():
        if not _good_entry(server, v):
            raise WgtError(f'{NAME}: bad entry for {server!r} (want {{"number": {SERVER_FIRST}-{SERVER_LAST}}}, '
                           f'"was": [its earlier numbers], "removed": "YYYY-MM-DD" once gone): {json.dumps(v)}')
        out[server] = Entry(v["number"], list(v.get("was", [])), v.get("removed", ""))
    return out


def format_entries(entries: Mapping[str, Entry]) -> str:
    data = {s: {"number": e.number, **({"was": e.was} if e.was else {}),
                **({"removed": e.removed} if e.removed else {})}
            for s, e in sorted(entries.items(), key=lambda kv: kv[1].number)}
    return json.dumps(data, indent=2) + "\n"


def holder(entries: Mapping[str, Entry], number: int, but: str = "") -> str:
    """The server that has or had <number> (other than <but>; "" if none)."""
    return next((s for s, e in sorted(entries.items())
                 if s != but and (e.number == number or number in e.was)), "")


def next_number(entries: Mapping[str, Entry]) -> int:
    """The next number wgt-ctl hands out: the lowest no server has or had. Not one above
    the highest: a solo server's own number (wgt counts down from 254) adopted into the
    fleet would end the count there, with nearly every number unused."""
    used = {n for e in entries.values() for n in [e.number, *e.was]}
    number = next((n for n in range(SERVER_FIRST, SERVER_LAST + 1) if n not in used), None)
    if number is None:
        raise WgtError(f"no server numbers left ({SERVER_FIRST}-{SERVER_LAST}): wgt-ctl gives each one once")
    return number


def given(entries: Mapping[str, Entry], server: str, number: int) -> Dict[str, Entry]:
    """<entries> with <server> recorded as <number> (an earlier one of its own stays taken)."""
    out = {s: Entry(e.number, list(e.was), e.removed) for s, e in entries.items()}
    old = out.get(server)
    was = [] if old is None else [n for n in [*old.was, old.number] if n != number]
    out[server] = Entry(number, list(dict.fromkeys(was)))
    return out


def reconcile(entries: Mapping[str, Entry], seen: Mapping[str, str]) -> Tuple[Dict[str, Entry], List[str]]:
    """<entries> with the servers' own numbers (<seen>: server -> its number word, as
    `wgt number --tsv` says) adopted where they're free, and what doesn't line up, each
    with its fix. Nothing here renumbers a server: only `wgt-ctl <server> number` does."""
    out = {s: Entry(e.number, list(e.was), e.removed) for s, e in entries.items()}
    notes: List[str] = []
    for server in sorted(seen):
        word, e = seen[server], out.get(server)
        own = number_of(word) if valid_server_number(word) else None
        if own is None:
            if e is not None:
                notes.append(f"{server} has no number, but {e.number} in the fleet "
                             f"(give it that one: wgt-ctl {server} number)")
            elif word == OLD_NUMBER:
                notes.append(f"{server} has no number: on {OLD_SERVER} until it gets one (wgt-ctl {server} number)")
            elif word == NO_NUMBER:
                notes.append(f"{server} has no number: no static addresses (wgt-ctl {server} number)")
            continue
        if e is not None:
            if e.number != own:
                notes.append(f"{server} is number {own}, but {e.number} in the fleet (wgt-ctl {server} number "
                             f"{e.number} gives it the fleet's; wgt-ctl {server} number {own} keeps its own, if free)")
            continue
        taken = holder(out, own)
        if taken:
            notes.append(f"{server} is number {own}, which the fleet has for {taken}: one of them needs another "
                         f"(wgt-ctl {server} number gives {server} the next free one)")
            continue
        out = given(out, server, own)
        notes.append(f"{server}: its own number {own} adopted into the fleet")
    return out, notes
