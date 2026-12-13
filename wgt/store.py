"""The server's own files, and their formats (running servers have these files,
so keep them compatible):

  wg-tools.state     KEY=value lines; the last one for a key wins
  clients.db         "name ip public-key allowed-ips" (no private keys)
  clients.disabled   one name per line
  clients.disabled-all   one name per line: what `client disable --all` turned off
  clients.resend     one name per line: configs whose "# device-network:" changed (the
                     server's number did) and that haven't been handed out since
  clients.handshakes "public-key unix-time": each config's newest handshake, kept by
                     the device watchdog (WireGuard forgets it when wg0 reloads a peer)
  exits.db           "code idx provider place...": one word for whose network it is ("-": none);
                     a file under an earlier header is "code idx label...", read as split_label says
  exits.routes       "code cidr[,cidr]": a routes-only jump's subnets (wgt jump routes)
  devices.db         "device number [groups]" (its static address; who it can reach)
  wg-tools.backups   "path<TAB>original-copy|NEW"

Elsewhere: the history, /var/log/wireguard-tools.log, one line per change
(system.history_line), appended by system.Runner.record and read by
system.read_history.

Reading is pure; writes return the new text, and system.Files writes it."""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Dict, Iterable, List, Optional, Tuple

from .const import DEVICE_CTL_FIRST, DEVICE_DIRECT_FIRST, DEVICE_DIRECT_LAST, EXIT_MAX
from .errors import WgtError

if TYPE_CHECKING:
    from .const import Paths

Reader = Callable[[str], Optional[str]]

CLIENTS_HEADER = "# wireguard-tools clients: name ip public-key allowed-ips (no private keys)"
EXITS_HEADER = "# wireguard-tools jumps: code idx provider place (wgt jump add)"
ROUTES_HEADER = "# wireguard-tools jump routes: code cidr[,cidr] (wgt jump routes; none listed: all its traffic)"
DEVICES_HEADER = "# wireguard-tools devices: device number [group,group] (its static address, who it can reach)"

_EXIT_CODE = re.compile(r"[a-z][a-z0-9-]{0,4}[a-z0-9]")
_CLIENT_BASE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_SURROGATE = re.compile(r"[\ud800-\udfff]")   # a byte read_text kept that wasn't UTF-8


def read_text(path: str) -> Optional[str]:
    """A file's text (None if it doesn't exist). Line endings and any non-UTF-8
    bytes are kept as they are, so comparing and rewriting is exact."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise WgtError(f"cannot read {path}: {e.strerror}") from None


def is_nonempty(path: str) -> bool:
    """A file with something in it (a key file counts only then)."""
    return os.path.isfile(path) and os.path.getsize(path) > 0


def entries(text: Optional[str]) -> List[str]:
    """Lines that aren't blank or comments: a database's entries, a config's settings."""
    if not text:
        return []
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


# --- state ---

def state_get(text: Optional[str], key: str) -> str:
    """<key>'s value in wg-tools.state ("" if unset; the last line wins)."""
    value = ""
    for line in (text or "").splitlines():
        if line.startswith(key + "="):
            value = line[len(key) + 1:]
    return value


def state_set(text: Optional[str], key: str, value: str) -> str:
    if "\n" in value or "\r" in value:   # it would read back as another key
        raise WgtError(f"a saved value can't span lines: {key}")
    return state_unset(text, key) + f"{key}={value}\n"


def state_unset(text: Optional[str], key: str) -> str:
    lines = [line for line in (text or "").splitlines() if not line.startswith(key + "=")]
    return "\n".join(lines) + ("\n" if lines else "")


def saved_settings(text: Optional[str], keys: Iterable[str]) -> Dict[str, str]:
    """Saved values for <keys>."""
    return {k: state_get(text, k) for k in keys}


# --- names ---

def one_line(value: str) -> str:
    """<value> on one line, runs of whitespace as one space (a label in exits.db, a
    location), and UTF-8: a byte that isn't (read_text keeps it as a surrogate, from
    an old export's comment, say) becomes "?". Labels reach every config of a jump,
    and wireguard-tunnels refuses a config that isn't UTF-8."""
    return " ".join(_SURROGATE.sub("?", value).split())


def is_utf8(text: str) -> bool:
    """<text> (read with read_text, or ssh's "surrogateescape") was UTF-8 throughout."""
    return not _SURROGATE.search(text)


def is_uint(word: str) -> bool:
    """Plain ASCII digits (str.isdigit also takes "²", which int() refuses)."""
    return bool(re.fullmatch(r"[0-9]+", word))


EXIT_CODE_RULE = ("2-6 of a-z0-9 and -, starting with a letter, not ending in -, not 'warp', 'host' or 'all' "
                  "(e.g. par-fr)")
HOST_EXIT = "host"   # the --exit word for this server's own way out
ALL_JUMPS = "all"    # warp rotate's word for this server and every jump
WARP_TAG = "warp"    # the name part of a config that goes through WARP


PROVIDER_RULE = "one word: a letter or digit first, then letters, digits, . _ or -, up to 24 (e.g. Proton)"
NO_PROVIDER = "-"
_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,23}")
# The providers an earlier label named, first word or as nord.sh's "(Nord us12)": the one word kept.
KNOWN_PROVIDERS = {"proton": "Proton", "protonvpn": "Proton", "nord": "Nord", "nordvpn": "Nord",
                   "mullvad": "Mullvad"}


def valid_provider(word: str) -> bool:
    """A jump's provider (PROVIDER_RULE), or NO_PROVIDER."""
    return word == NO_PROVIDER or bool(_PROVIDER.fullmatch(word))


def split_label(label: str) -> Tuple[str, str]:
    """An earlier one-piece label as (provider, place): a known provider's word first
    ("Proton Paris, France") or nord.sh's "(Nord us12)" last; else no provider, the
    label the place."""
    label = one_line(label)
    m = re.fullmatch(r"(.+?) \((\S+)(?: \S+)?\)", label)
    if m and m.group(2).lower() in KNOWN_PROVIDERS:
        return KNOWN_PROVIDERS[m.group(2).lower()], m.group(1)
    first, _, rest = label.partition(" ")
    if rest and first.lower() in KNOWN_PROVIDERS:
        return KNOWN_PROVIDERS[first.lower()], rest
    return NO_PROVIDER, label


def jump_display(place: str, provider: str) -> str:
    """A jump for people: "Paris, France (Proton)", or the place alone."""
    return f"{place} ({provider})" if provider and provider != NO_PROVIDER else place


def valid_exit_code(code: str) -> bool:
    """See EXIT_CODE_RULE (the code names interfaces px-<code>, wx-<code>). What a
    server already has is read by this; a new code also passes new_exit_code."""
    return bool(_EXIT_CODE.fullmatch(code)) and code not in (HOST_EXIT, WARP_TAG)


def new_exit_code(code: str) -> bool:
    """A code a new jump may take: valid, and not ALL_JUMPS (reserved later: a jump
    called that, if any, still reads, but couldn't be rotated alone)."""
    return valid_exit_code(code) and code != ALL_JUMPS


def split_name(name: str) -> Tuple[str, bool, str]:
    """A config name [warp.][<jump>.]<device> as (jump code or "", WARP on,
    device): warp.par-fr.mbp-1 -> ("par-fr", True, "mbp-1"). Not validated
    (valid_client_name does that)."""
    parts = name.split(".")
    device, pre = parts[-1], parts[:-1]
    warp = bool(pre) and pre[0] == WARP_TAG
    if warp:
        pre = pre[1:]
    return (pre[0] if pre else ""), warp, device


def config_name(code: str, warp: bool, device: str) -> str:
    """The config name for a device's exit and WARP: split_name reversed."""
    return ".".join(([WARP_TAG] if warp else []) + ([code] if code else []) + [device])


def client_exit(name: str) -> str:
    """A config's jump code (from its name), empty for the host."""
    return split_name(name)[0]


def name_warp(name: str) -> bool:
    """A config goes through WARP: its name has the warp part."""
    return split_name(name)[1]


def valid_client_name(name: str) -> Optional[str]:
    """None if <name> is a valid config name ([warp.][<jump>.]<device>), else why not."""
    shape = f"a config name is [warp.][<jump>.]<device>, the device 1-32 of [A-Za-z0-9_-]: '{name}'"
    parts = name.split(".")
    code, warp, device = split_name(name)
    if len(parts) - 1 != bool(code) + warp or not _CLIENT_BASE.fullmatch(device):
        return shape
    if code and not valid_exit_code(code):
        return f"bad jump code in config name '{name}' (see: wgt jump list)"
    return None


# --- clients ---

def device_of(name: str) -> str:
    """The device part of a config name: warp.par-fr.mbp-1 -> mbp-1."""
    return split_name(name)[2]


def device_key(name: str) -> Tuple[str, bool, str, bool]:
    """Sort key grouping configs by device: the host first, then jumps by
    code; within each, the plain one before the WARP one."""
    code, warp, device = split_name(name)
    return device.lower(), bool(code), code, warp


@dataclass
class Client:
    """A clients.db entry: one tunnel config, named [warp.][<jump>.]<device>."""

    name: str
    ip: str
    pub: str
    allowed: str = ""                                   # comma list, no spaces
    raw: str = field(default="", compare=False, repr=False)   # the line as read

    @property
    def exit(self) -> str:
        return client_exit(self.name)

    def line(self) -> str:
        """The clients.db line: as read, or built from the fields."""
        return self.raw or self.fields_line()

    def fields_line(self) -> str:
        return " ".join(x for x in (self.name, self.ip, self.pub, self.allowed) if x)


def _is_ipv4(word: str) -> bool:
    try:
        ipaddress.IPv4Address(word)
    except ValueError:
        return False
    return True


def parse_clients(text: Optional[str]) -> List[Client]:
    """clients.db entries; one without a valid IPv4 address is refused."""
    out = []
    for line in entries(text):
        f = line.split() + ["", "", ""]
        if not _is_ipv4(f[1]) or not f[2]:
            raise WgtError(f"clients.db: bad line (want 'name ip public-key [allowed-ips]'): {line}")
        out.append(Client(f[0], f[1], f[2], f[3], raw=line))
    return out


def _with_header(header: str, lines: Iterable[str]) -> str:
    """A database's text: its header, then one line per entry."""
    return "\n".join([header, *lines]) + "\n"


def format_clients(lines: Iterable[str]) -> str:
    """clients.db text: the header, then one line per client."""
    return _with_header(CLIENTS_HEADER, lines)


def put_client(text: Optional[str], name: str, entry: Optional[Client] = None) -> str:
    """clients.db with <name> removed (other lines kept as they are),
    optionally adding <entry> at the end."""
    lines = [c.line() for c in parse_clients(text) if c.name != name]
    if entry is not None:
        lines.append(entry.fields_line())
    return format_clients(lines)


def parse_disabled(text: Optional[str]) -> List[str]:
    """clients.disabled (and the other lists of names: clients.disabled-all, clients.resend):
    one name per line."""
    return [line for line in (text or "").splitlines() if line]


def set_disabled(text: Optional[str], name: str, disabled: bool) -> str:
    """clients.disabled (or another list of names) with <name> added (disabled) or dropped."""
    names = [n for n in parse_disabled(text) if n != name]
    if disabled:
        names.append(name)
    return "".join(n + "\n" for n in names)


def parse_handshakes(text: Optional[str]) -> Dict[str, int]:
    """clients.handshakes: public key -> unix time of its newest handshake."""
    out: Dict[str, int] = {}
    for line in (text or "").splitlines():
        f = line.split()
        if len(f) == 2 and is_uint(f[1]):
            out[f[0]] = int(f[1])
    return out


def render_handshakes(times: Dict[str, int]) -> str:
    return "".join(f"{pub} {ts}\n" for pub, ts in sorted(times.items()))


# --- exits ---

@dataclass
class Exit:
    """An exits.db entry: code, index (tables and fwmark), where it leaves (place) and
    whose network that is (provider, NO_PROVIDER for none)."""

    code: str
    idx: int
    place: str
    provider: str = NO_PROVIDER
    raw: str = field(default="", compare=False, repr=False)

    @property
    def label(self) -> str:
        """The jump for people: "Paris, France (Proton)" (jump_display)."""
        return jump_display(self.place, self.provider)

    def line(self) -> str:
        """The exits.db line: as read, or built from the fields."""
        return self.raw or self.fields_line()

    def fields_line(self) -> str:
        return f"{self.code} {self.idx} {self.provider or NO_PROVIDER} {self.place}"

    @property
    def px(self) -> str:
        """Its jump tunnel's interface."""
        return f"px-{self.code}"

    @property
    def wx(self) -> str:
        """Its WARP tunnel's interface (inside the jump one)."""
        return f"wx-{self.code}"

    @property
    def units(self) -> List[str]:
        """Its wg-quick units, in start order (jump first)."""
        return [f"wg-quick@{self.px}", f"wg-quick@{self.wx}"]


def exits_current(text: Optional[str]) -> bool:
    """exits.db is in today's format (EXITS_HEADER), or has nothing to convert."""
    return not entries(text) or EXITS_HEADER in (text or "").splitlines()


def parse_exits(text: Optional[str]) -> List[Exit]:
    """exits.db entries. A bad index is refused: tables derive from it (an
    out-of-range one could even name the main routing table). A file under an
    earlier header has one label for both (split_label); its lines aren't kept
    as read, so the next write puts every entry in today's format."""
    out = []
    current = exits_current(text)
    for line in entries(text):
        f = line.split()
        if len(f) < 2 or not valid_exit_code(f[0]) or not is_uint(f[1]) \
                or not 1 <= int(f[1]) <= EXIT_MAX or (current and (len(f) < 4 or not valid_provider(f[2]))):
            want = "code index provider place" if current else "code index label"
            raise WgtError(f"exits.db: bad line (want '{want}', index 1-{EXIT_MAX}): {line}")
        if current:   # the line itself kept as is
            out.append(Exit(f[0], int(f[1]), one_line(" ".join(f[3:])), f[2], raw=line))
        else:
            provider, place = split_label(" ".join(f[2:]))
            out.append(Exit(f[0], int(f[1]), place or f[0], provider))   # no label: the code, as jump add does
    return out


def put_exit(text: Optional[str], code: str, entry: Optional[Exit] = None) -> str:
    """exits.db with <code> removed (other lines kept as they are, in today's format),
    optionally adding <entry> at the end."""
    lines = [e.line() for e in parse_exits(text) if e.code != code]
    if entry is not None:
        lines.append(entry.fields_line())
    return _with_header(EXITS_HEADER, lines)


# --- routes-only jumps ---

def parse_cidrs(word: str) -> Tuple[str, ...]:
    """A comma list of IPv4 networks (address/prefix), each once, in the order given,
    as ipaddress writes them. Not 0.0.0.0/0: that's every address, a normal jump."""
    nets: List[str] = []
    for part in (p.strip() for p in word.split(",")):
        if not part:
            continue
        try:
            net = ipaddress.IPv4Network(part)
        except ValueError:
            raise WgtError(f"not an IPv4 network (its first address/prefix, e.g. 10.20.30.0/24): '{part}'") from None
        if net.prefixlen == 0:
            raise WgtError(f"{part} is every address: leave out the routes for a normal jump")
        if net.with_prefixlen not in nets:
            nets.append(net.with_prefixlen)
    if not nets:
        raise WgtError(f"no networks in '{word}' (e.g. 10.20.30.0/24)")
    return tuple(nets)


def parse_routes(text: Optional[str]) -> Dict[str, Tuple[str, ...]]:
    """exits.routes: jump code -> the subnets its configs send through it."""
    out: Dict[str, Tuple[str, ...]] = {}
    for line in entries(text):
        f = line.split()
        if len(f) != 2 or not valid_exit_code(f[0]) or f[0] in out:
            raise WgtError(f"exits.routes: bad line (want 'code cidr[,cidr]', a code once): {line}")
        try:
            out[f[0]] = parse_cidrs(f[1])
        except WgtError as e:
            raise WgtError(f"exits.routes: bad line ({e}): {line}") from e
    return out


def put_routes(text: Optional[str], code: str, routes: Iterable[str]) -> str:
    """exits.routes with <code>'s line replaced by <routes> (none: dropped)."""
    found = {c: r for c, r in parse_routes(text).items() if c != code}
    nets = tuple(routes)
    if nets:
        found[code] = nets
    return _with_header(ROUTES_HEADER, (f"{c} {','.join(r)}" for c, r in found.items()))


# --- devices ---

@dataclass
class Device:
    """A devices.db entry: a device (all its configs) and its static number."""

    name: str
    number: int
    groups: Tuple[str, ...] = ()

    def line(self) -> str:
        return f"{self.name} {self.number}" + (f" {','.join(self.groups)}" if self.groups else "")


_GROUP = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")


def parse_groups(word: str) -> Tuple[str, ...]:
    """A comma list of group names, each once, in the order given; a bad name is refused."""
    groups = tuple(dict.fromkeys(g.strip() for g in word.split(",") if g.strip()))
    bad = [g for g in groups if not _GROUP.fullmatch(g)]
    if bad or not groups:
        raise WgtError(f"a group name is 1-32 of [A-Za-z0-9_-], starting with a letter: '{word}'")
    return groups


def valid_device_number(number: int) -> bool:
    return DEVICE_CTL_FIRST <= number <= DEVICE_DIRECT_LAST


def parse_devices(text: Optional[str]) -> List[Device]:
    """devices.db entries; a bad number is refused, and so is a name or number
    used twice: one static address can only forward to one device."""
    out: List[Device] = []
    for line in entries(text):
        f = line.split()
        if len(f) not in (2, 3) or not _CLIENT_BASE.fullmatch(f[0]) or not is_uint(f[1]) \
                or not valid_device_number(int(f[1])):
            raise WgtError(f"devices.db: bad line (want 'device number [groups]', number "
                           f"{DEVICE_CTL_FIRST}-{DEVICE_DIRECT_LAST}): {line}")
        try:
            groups = parse_groups(f[2]) if len(f) == 3 else ()
        except WgtError as e:
            raise WgtError(f"devices.db: bad line ({e}): {line}") from e
        if any(d.name == f[0] or d.number == int(f[1]) for d in out):
            raise WgtError(f"devices.db: that device or number is already listed: {line}")
        out.append(Device(f[0], int(f[1]), groups))
    return out


def rename_device(text: Optional[str], old: str, new: str) -> str:
    """devices.db with <old>'s line now <new>'s, in one write."""
    d = next((x for x in parse_devices(text) if x.name == old), None)
    return put_device(put_device(text, old), new, d.number, d.groups) if d else (text or "")


def put_device(text: Optional[str], name: str, number: Optional[int] = None,
               groups: Optional[Tuple[str, ...]] = None) -> str:
    """devices.db with <name> removed, optionally added back with <number> and
    <groups> (None: the ones it has)."""
    found = parse_devices(text)
    had = next((d.groups for d in found if d.name == name), ())
    kept = [d for d in found if d.name != name]
    if number is not None:
        kept.append(Device(name, number, had if groups is None else groups))
    return _with_header(DEVICES_HEADER, (d.line() for d in kept))


def next_direct_number(devices: Iterable[Device]) -> Optional[int]:
    """The number a `wgt client add` takes: below the lowest in the direct range,
    so a freed one isn't handed out again; once at the bottom, the highest free
    (None if there's none left)."""
    used = {d.number for d in devices if d.number >= DEVICE_DIRECT_FIRST}
    below = min(used) - 1 if used else DEVICE_DIRECT_LAST
    if below >= DEVICE_DIRECT_FIRST:
        return below
    return next((n for n in range(DEVICE_DIRECT_LAST, DEVICE_DIRECT_FIRST - 1, -1) if n not in used), None)


# --- backup record ---

def backup_orig(text: Optional[str], path: str) -> str:
    """A file's original copy (what rollback restores), NEW if we created it, "" if unknown."""
    for line in (text or "").splitlines():
        recorded, _, orig = line.partition("\t")
        if recorded == path:
            return orig
    return ""


def backup_record(text: Optional[str], path: str, orig: str) -> str:
    """Add <path> -> <orig> unless the file is already recorded."""
    if any(line.partition("\t")[0] == path for line in (text or "").splitlines()):
        return text or ""
    return (text or "") + f"{path}\t{orig}\n"


def backup_forget(text: Optional[str], path: str) -> str:
    """The backup record without <path>."""
    return "".join(line + "\n" for line in (text or "").splitlines() if line.partition("\t")[0] != path)


# --- the whole picture, read once ---

@dataclass
class Snapshot:
    """What a command needs to know about the server's files."""

    state: Optional[str]
    clients: List[Client]
    disabled: List[str]
    exits: List[Exit]
    devices: List[Device] = field(default_factory=list)
    routes: Dict[str, Tuple[str, ...]] = field(default_factory=dict)   # exits.routes
    resend: List[str] = field(default_factory=list)   # clients.resend

    def host_label(self) -> str:
        """This server as a way out, for people: host:<its location>."""
        loc = state_get(self.state, "LOCATION")
        return f"{HOST_EXIT}:{loc}" if loc else HOST_EXIT

    def jump_label(self, code: str) -> str:
        """A jump as a way out, for people: jump:<its label>."""
        e = self.exit(code)
        return f"jump:{(e.label if e else '') or code}"

    def client(self, name: str) -> Optional[Client]:
        return next((c for c in self.clients if c.name == name), None)

    def exit(self, code: str) -> Optional[Exit]:
        return next((e for e in self.exits if e.code == code), None)

    def exit_clients(self, code: str) -> List[Client]:
        return [c for c in self.clients if c.exit == code]

    def exit_routes(self, code: str) -> Tuple[str, ...]:
        """Jump <code>'s subnets if it's routes-only (its configs send only those through
        it), else none."""
        return self.routes.get(code, ()) if self.exit(code) else ()

    def client_routes(self, client: Client) -> Tuple[str, ...]:
        """The subnets a config sends through its jump, if that's all it does: a WARP-off
        config of a routes-only jump. None for every other config."""
        return () if not client.exit or name_warp(client.name) else self.exit_routes(client.exit)

    def device_number(self, name: str) -> Optional[int]:
        """Device <name>'s static number (None if it has none)."""
        return next((d.number for d in self.devices if d.name == name), None)

    def device_groups(self, name: str) -> Tuple[str, ...]:
        """Device <name>'s groups (none: isolated)."""
        return next((d.groups for d in self.devices if d.name == name), ())

    def device_clients(self, name: str) -> List[Client]:
        """Device <name>'s configs."""
        return [c for c in self.clients if device_of(c.name) == name]

    def device_names(self) -> List[str]:
        """Every device with a config, in clients.db order."""
        return list(dict.fromkeys(device_of(c.name) for c in self.clients))

    def is_disabled(self, name: str) -> bool:
        return name in self.disabled

    def direct_clients(self) -> List[Client]:
        """Host configs without warp (out this server's IP)."""
        return [c for c in self.clients if not c.exit and not name_warp(c.name)]

    def main_clients(self) -> List[Client]:
        """Every config whose internet leaves from this server's IP (the main table):
        the plain host ones, and those of routes-only jumps."""
        return [c for c in self.clients if not name_warp(c.name) and (not c.exit or self.client_routes(c))]


def load(paths: Paths, read: Optional[Reader] = None) -> Snapshot:
    """Read the server's files (through <read>, default read_text)."""
    read = read or read_text
    return Snapshot(
        state=read(paths.state),
        clients=parse_clients(read(paths.client_db)),
        disabled=parse_disabled(read(paths.disabled_db)),
        exits=parse_exits(read(paths.exit_db)),
        devices=parse_devices(read(paths.device_db)),
        routes=parse_routes(read(paths.exit_routes_db)),
        resend=parse_disabled(read(paths.resend_db)),
    )


def psk_reader(paths: Paths, read: Optional[Reader] = None) -> Callable[[str], str]:
    """A function: client name -> its preshared key (trailing newlines removed),
    or "" if it has none."""
    read = read or read_text

    def psk(name: str) -> str:
        return (read(paths.psk(name)) or "").rstrip("\n")
    return psk
