"""fleet/pucknet.json: pucknet's fleet secret and slots. pucknet is the dormant WireGuard
link between the boxes (NETWORKS.md): cable one box's WAN into another's LAN, and each
reaches the other at 10.102.0.<slot>, and its LAN at 10.102.<slot>.x. No ssh here: wrt-ctl
sync and tpk-ctl pucknet take what a box is given from it (box_files).

  {
    "secret": "<base64, 32 bytes>",       never leaves this machine
    "psk": 1,                              the fleet PresharedKey's number: replacing it bumps this
    "slots": {
      "fruitsalad-tm": {"slot": 1},
      "puck1": {"slot": 2, "map": false},             a Pi puck: no LAN of its own, no map
      "lost": {"slot": 3, "revoked": "2026-12-13"},   revoked: no peer anywhere, never given again
      "nug": {"slot": 4, "join": false}               doesn't join through its uplink ("host": false:
    }                                                 boxes cabled into its LAN can't join it)
  }

Each slot's keys are worked out from the secret, so every box can be given every slot's
public key, the spare ones included, before those boxes exist: a new box is reached by
the others without syncing them. A box holds only its own private key; the secret stays
here. Slots count up from 1, and are never given twice."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .. import store
from ..errors import WgtError
from . import home
from .x25519 import clamp, public_key

NAME = "fleet/pucknet.json"
SLOT_FIRST, SLOT_LAST = 1, 254
SPARE = 8                       # peers each box holds for slots not given yet
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class Slot:
    slot: int
    map: bool = True                # its LAN is mapped at 10.102.<slot>.0/24 (not a Pi puck's)
    revoked: str = ""               # the day `pucknet revoke` retired it
    join: bool = True               # it joins boxes through its uplink
    host: bool = True               # boxes cabled into its LAN can join it


@dataclass
class Fleet:
    secret: str
    psk: int = 1
    slots: Dict[str, Slot] = field(default_factory=dict)


def new_fleet() -> Fleet:
    return Fleet(base64.b64encode(os.urandom(32)).decode())


def _secret_ok(v: object) -> bool:
    try:
        return isinstance(v, str) and len(base64.b64decode(v, validate=True)) == 32
    except ValueError:
        return False


def _slot_ok(v: object) -> bool:
    return type(v) is int and SLOT_FIRST <= v <= SLOT_LAST   # type: ignore[operator]


def _good_slot(name: str, v: object) -> bool:
    if not name or not isinstance(v, dict) or set(v) - {"slot", "map", "revoked", "join", "host"}:
        return False
    revoked = v.get("revoked", "")
    return (_slot_ok(v.get("slot")) and all(isinstance(v.get(k, True), bool) for k in ("map", "join", "host"))
            and isinstance(revoked, str) and (revoked == "" or bool(DATE.fullmatch(revoked))))


def parse(text: Optional[str]) -> Optional[Fleet]:
    """The file's fleet; None when there's no file (or it's empty) yet."""
    if not text or not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise WgtError(f"{NAME}: not JSON ({e})") from None
    if not isinstance(data, dict) or set(data) - {"secret", "psk", "slots"} or not _secret_ok(data.get("secret")):
        raise WgtError(f'{NAME}: want {{"secret": <base64 of 32 bytes>, "psk": <n>, "slots": {{...}}}}')
    psk, slots = data.get("psk", 1), data.get("slots", {})
    if type(psk) is not int or psk < 1 or not isinstance(slots, dict):
        raise WgtError(f'{NAME}: "psk" is a number from 1, "slots" an object of boxes')
    out: Dict[str, Slot] = {}
    for name, v in slots.items():
        if not _good_slot(name, v):
            raise WgtError(f'{NAME}: bad slot for {name!r} (want {{"slot": {SLOT_FIRST}-{SLOT_LAST}, '
                           f'"map": false for a Pi puck, "revoked": "YYYY-MM-DD" once revoked, '
                           f'"join"/"host": false when off}}): {json.dumps(v)}')
        out[name] = Slot(v["slot"], v.get("map", True), v.get("revoked", ""), v.get("join", True), v.get("host", True))
    taken: Dict[int, str] = {}
    for name, s in sorted(out.items()):
        if s.slot in taken:
            raise WgtError(f"{NAME}: slot {s.slot} is both {taken[s.slot]}'s and {name}'s: give one of them up by hand")
        taken[s.slot] = name
    return Fleet(data["secret"], psk, out)


def format_fleet(fleet: Fleet) -> str:
    slots = {n: {"slot": s.slot, **({} if s.map else {"map": False}), **({"revoked": s.revoked} if s.revoked else {}),
                 **({} if s.join else {"join": False}), **({} if s.host else {"host": False})}
             for n, s in sorted(fleet.slots.items(), key=lambda kv: kv[1].slot)}
    return json.dumps({"secret": fleet.secret, "psk": fleet.psk, "slots": slots}, indent=2) + "\n"


def next_slot(fleet: Fleet) -> int:
    """The lowest slot never given (a revoked one stays taken)."""
    used = {s.slot for s in fleet.slots.values()}
    n = next((n for n in range(SLOT_FIRST, SLOT_LAST + 1) if n not in used), None)
    if n is None:
        raise WgtError(f"no pucknet slots left ({SLOT_FIRST}-{SLOT_LAST}): each is given once")
    return n


def assign(fleet: Fleet, name: str, has_map: bool) -> Tuple[Slot, bool]:
    """<name>'s slot, given now if it has none (changes <fleet>), and whether it was just
    given. Its map follows what the box is (a Pi puck has none). A revoked box gets none."""
    s = fleet.slots.get(name)
    if s is not None and s.revoked:
        raise WgtError(f"{name}'s pucknet slot {s.slot} was revoked on {s.revoked}: it gets no other "
                       f"(a box revoked by mistake: edit {NAME} by hand)")
    if s is None:
        s = fleet.slots[name] = Slot(next_slot(fleet), has_map)
        return s, True
    s.map = has_map
    return s, False


SWITCHES = ("join", "host")


def switch(fleet: Fleet, name: str, which: str, on: bool) -> Slot:
    """Turn <name>'s join (through its uplink) or host (boxes on its LAN) on or off."""
    if which not in SWITCHES:
        raise WgtError(f"pucknet's switches are {' and '.join(SWITCHES)} (got: {which})")
    s = fleet.slots.get(name)
    if s is None:
        raise WgtError(f"{name} has no pucknet slot in {NAME} yet (its first pucknet run gives it one)")
    setattr(s, which, on)
    return s


def revoke(fleet: Fleet, name: str, today: str) -> Slot:
    s = fleet.slots.get(name)
    if s is None:
        raise WgtError(f"{name} has no pucknet slot in {NAME}")
    if not s.revoked:
        s.revoked = today
    return s


def _derive(secret: str, label: str) -> bytes:
    return hmac.new(base64.b64decode(secret), label.encode(), hashlib.sha256).digest()


def private_key(fleet: Fleet, slot: int) -> str:
    """Slot <slot>'s WireGuard private key (base64): a clamped HMAC-SHA256 of the secret."""
    return base64.b64encode(clamp(_derive(fleet.secret, f"pucknet slot {slot}"))).decode()


def slot_public_key(fleet: Fleet, slot: int) -> str:
    return public_key(private_key(fleet, slot))


def psk(fleet: Fleet) -> str:
    """The fleet PresharedKey (base64), number <fleet.psk>: replaced by bumping it."""
    return base64.b64encode(_derive(fleet.secret, f"pucknet psk {fleet.psk}")).decode()


@dataclass
class Peer:
    slot: int
    public_key: str
    allowed: List[str]
    name: str = "-"                 # the box's name, for its pages; "-": a spare slot


def address(slot: int) -> str:
    return f"10.102.0.{slot}"


def lan_map(slot: int) -> str:
    return f"10.102.{slot}.0/24"


def ssh_alias(name: str) -> str:
    """ssh's name for <name>'s host key over pucknet (HostKeyAlias): either tool's."""
    return f"pucknet-{name}"


def reach_address(name: str) -> str:
    """<name>'s pucknet address, for either tool to try when its usual way doesn't answer:
    "" without a live slot."""
    fleet = load()
    slot = fleet.slots.get(name) if fleet else None
    return address(slot.slot) if slot and not slot.revoked else ""


def peers(fleet: Fleet, name: str) -> List[Peer]:
    """What <name>'s box holds: a peer per live slot but its own, and the next SPARE slots
    not given yet (a box that takes one is reached with no sync here). A slot whose box has
    no map (a Pi puck) carries its address only; a spare one carries both."""
    own = fleet.slots[name].slot
    live = sorted((s.slot, s.map, n) for n, s in fleet.slots.items() if not s.revoked and n != name)
    used = {s.slot for s in fleet.slots.values()}
    spare = [n for n in range(SLOT_FIRST, SLOT_LAST + 1) if n not in used][:SPARE]
    out = []
    for slot, has_map, box in live + [(n, True, "-") for n in spare]:
        if slot == own:
            continue
        allowed = [f"{address(slot)}/32"] + ([lan_map(slot)] if has_map else [])
        out.append(Peer(slot, slot_public_key(fleet, slot), allowed, box))
    return sorted(out, key=lambda p: p.slot)


def peers_text(fleet: Fleet, name: str) -> str:
    """The peers file a box is given (/etc/pucknet/peers): its own slot, whether its LAN is
    mapped, and its switches (slot <n> map|nomap join|nojoin host|nohost), then one line per
    peer: peer <slot> <public key> <allowed IPs, comma-separated> <the box's name, or - for
    a spare slot: only its pages read it>. No private key in it: those go apart (rule 6)."""
    s = fleet.slots[name]
    lines = [f"slot {s.slot} {'map' if s.map else 'nomap'} {'join' if s.join else 'nojoin'} "
             f"{'host' if s.host else 'nohost'}"]
    lines += [f"peer {p.slot} {p.public_key} {','.join(p.allowed)} {p.name}" for p in peers(fleet, name)]
    return "\n".join(lines) + "\n"


def load() -> Optional[Fleet]:
    return parse(store.read_text(home.pucknet_file()))


def save(fleet: Fleet) -> None:
    """Whole or not at all, 0600: the secret is every box's pucknet key."""
    from .remote import write_local
    write_local(home.pucknet_file(), format_fleet(fleet))


def slot_for(name: str, has_map: bool, today: str) -> Tuple[Fleet, Slot, List[str]]:
    """<name>'s slot, with the fleet file made (a new secret) or the slot given when need
    be, and saved; what was done, to say. Run by each box's pucknet run."""
    fleet, notes = load(), []
    if fleet is None:
        fleet = new_fleet()
        notes.append(f"made {home.shown(home.pucknet_file())}: pucknet's secret; back it up, it never leaves "
                     "this machine")
    before = format_fleet(fleet)
    slot, new = assign(fleet, name, has_map)
    if new:
        notes.append(f"{name} is pucknet slot {slot.slot}: 10.102.0.{slot.slot}")
    if format_fleet(fleet) != before or notes:
        save(fleet)
    return fleet, slot, notes


def box_files(fleet: Fleet, name: str) -> Dict[str, str]:
    """What a box is given, by its name in /etc/pucknet/: its own private key and the
    fleet PresharedKey (each alone in its file, sent on stdin: rule 6), and the peers."""
    s = fleet.slots[name]
    return {"key": private_key(fleet, s.slot) + "\n", "psk": psk(fleet) + "\n", "peers": peers_text(fleet, name)}


HELPER = ("appliances", "pucknet", "pucknet")      # the box's helper, under the checkout
HELPER_PATH = "/usr/local/sbin/pucknet"


def port(repo: str) -> str:
    """PUCKNET_PORT: its one home is the box's helper (every box listens there)."""
    with open(os.path.join(repo, *HELPER), encoding="utf-8") as f:
        m = re.search(r"^PUCKNET_PORT=(\d+)", f.read(), re.M)
    if not m:
        raise ValueError("the pucknet helper has no PUCKNET_PORT=")
    return m.group(1)


# --- the command, the same in both tools: <tool> <box> pucknet [...] ---

USAGE = ("pucknet                      set it up on the box, or bring it up to date (the box's slot, its\n"
         "                               key and the others')\n"
         "pucknet join|host on|off     join through the box's uplink / let boxes cabled into its LAN join it\n"
         "pucknet revoke               retire the box's slot for good (a lost box): the others drop it at\n"
         "                               their next pucknet run\n"
         "pucknet psk new              a new fleet PresharedKey (pucknet secret new: every key new): a box\n"
         "                               not run since can't reach one that was")


def command(name: str, args: List[str], prog: str, apply: Callable[[], None], today: str) -> None:
    """<prog> <name> pucknet <args>: <apply> runs the box's pucknet run (the tool's own)."""
    from .applctl import ask_yes, die, log
    sub = args[0] if args else ""
    if not args:
        apply()
        return
    fleet = load()
    if fleet is None:
        die(f"no {NAME} yet: {prog} {name} pucknet makes it, with the box's slot")
    if sub in SWITCHES and len(args) == 2 and args[1] in ("on", "off"):
        switch(fleet, name, sub, args[1] == "on")
        save(fleet)
        log(f"{name}: pucknet {sub} {args[1]}")
        apply()
    elif args == ["revoke"]:
        s = fleet.slots.get(name)
        if s is None:
            die(f"{name} has no pucknet slot in {NAME}")
        if not s.revoked and not ask_yes(f"Retire {name}'s pucknet slot {s.slot} for good (it's never given again)?"):
            die("stopped; nothing was changed")
        revoke(fleet, name, today)
        save(fleet)
        log(f"slot {s.slot} retired: each other box drops it at its next pucknet run ({prog} <box> pucknet; "
            "wrt-ctl <router> sync)")
    elif args in (["psk", "new"], ["secret", "new"]):
        what = "every pucknet key and the PresharedKey" if sub == "secret" else "the fleet PresharedKey"
        if not ask_yes(f"Replace {what}? Each box takes it at its next pucknet run; till then, a box not run "
                       "since can't reach one that was"):
            die("stopped; nothing was changed")
        if sub == "secret":
            fleet.secret = new_fleet().secret
        else:
            fleet.psk += 1
        save(fleet)
        log(f"replaced {what}: run each box's pucknet ({prog} <box> pucknet; wrt-ctl <router> sync)")
    else:
        die(f"{prog} {name} " + USAGE.replace("\n", f"\n{prog} {name} "))


def settings(fleet: Fleet, name: str, repo: str) -> Dict[str, str]:
    """What a box's pucknet run sends it on stdin, as shell settings (openwrt-lib.sh's
    owrt_pucknet, puck-debian.sh's pucknet): the keys, the peers file, the port."""
    files = box_files(fleet, name)
    return {"PUCKNET_KEY": files["key"].strip(), "PUCKNET_PSK": files["psk"].strip(),
            "PUCKNET_PEERS": files["peers"], "PUCKNET_PORT": port(repo)}


# --- what a box's status says of it (wrt-ctl and tpk-ctl status; their LuCI pages say the
# same, kept in step by hand: luci/wrt.js and luci/tunnel-puck.js, pucknetWords) ---

def status_words(text: str) -> str:
    """The box's pucknet from its status lines (the helper's status, as each status script
    passes it on: PUCKNET_SLOT=<n>, then PUCKNET <address> <seconds> <endpoint> <name> <via>
    per box heard from): which boxes it's linked with, and which way. "" when it has none
    set up."""
    from .applctl import ago
    slot, links = "", []
    for line in text.splitlines():
        if line.startswith("PUCKNET_SLOT="):
            slot = line.split("=", 1)[1]
        f = line.split()
        if len(f) == 6 and f[0] == "PUCKNET":
            addr, age, ep, name, via = f[1:]
            who = f"{name} ({addr})" if name != "-" else f"a box at {addr}"
            at = ep.rsplit(":", 1)[0] if ep != "-" else ""
            links.append(f"{who}, cabled into this one" + (f" ({at})" if at else "") if via == "-"
                         else f"{who}, the box this one is cabled into ({via}" + (f", {at})" if at else ")"))
            links[-1] += f", handshake {ago(age)}"
    if not slot:
        return ""
    head = f"slot {slot} ({address(int(slot))})" if slot.isdigit() else f"slot {slot}"
    return f"{head}: " + ("; ".join(links) if links else "no box linked now")
