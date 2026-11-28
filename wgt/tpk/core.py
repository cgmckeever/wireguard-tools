"""tpk-ctl's ground floor: messages, questions, the settings files and their
checks. Everything here runs on this computer; reach.py is how it gets to the
puck and the gateways.

A puck's settings are fleet/appliances/<puck>/puck/puck.conf in the store (wgt/ctl/home.py),
plus one gateways/<gateway>.conf per gateway it serves and an optional wifi.conf.
They're NAME="value" lines (shell syntax, so they read the same on the puck
side's scripts), read strictly: a comment, a blank line or one assignment per
line, with $HOME the only thing expanded."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Dict, List, NoReturn, Optional

from ..ctl import home
from ..errors import WgtError

PROG = "tpk-ctl"
COMMANDS = [
    "new", "config", "ssh-config", "init", "gateway", "link", "exit", "client", "mode", "disable", "enable",
    "status", "wifi", "ap", "test", "ssh", "reboot", "shutdown", "all", "undo", "check", "port",
]
GATEWAY_VARS = [
    "TPK_ROUTING", "PUCK_PORT", "TPK_LINK", "GATEWAY_SSH", "GATEWAY_HOST", "CLIENT_IPS", "CLIENT_IP6S",
    "WG_IF", "WG_SUBNET", "WGT_SERVER", "JUMP_CODE", "JUMP_LABEL", "JUMP_LAN", "JUMP_LAN_CODE",
    "JUMP_LAN_LABEL", "JUMP_LANONLY", "JUMP_LANONLY_CODE", "JUMP_LANONLY_LABEL", "TPK_DISABLED",
    "TPK_DISABLED_CONFIGS",
]
# What ids.sh's link_ids sets (the link's names and numbers).
ID_VARS = [
    "LINK_IF", "KILL_NAME", "LINK_NET", "GATEWAY_LINK", "PUCK_LINK", "JUMP_NET", "TABLE", "PRIO_ROUTE",
    "PRIO_KILL", "LINK_N", "PK_IF", "RTUN_IF", "RTUN_LAN_IF", "RTUN_LO_IF", "RTUN_PORT", "RTUN_LAN_PORT",
    "RTUN_LO_PORT", "LAN_MAP",
]


def lan_as(lan: str, lan_map: str) -> str:
    """How a puck's LAN is reached through its LAN jumps: 192.168.1.0/24 and 10.100.0.0/24 ->
    "192.168.1.x as 10.100.0.x" (the /24 the puck is in, mapped one to one)."""
    if not lan or not lan_map or "/" not in lan:
        return ""
    net, bits = lan.split("/", 1)
    to = lan_map.split("/")[0].rsplit(".", 1)[0]
    if not bits.isdigit() or int(bits) < 24:
        return f"the /24 of it the puck is in, as {to}.x"      # a bigger LAN: only that /24 is mapped
    return f"{net.rsplit('.', 1)[0]}.x as {to}.x"


class Stop(Exception):
    """End the run with <code>, <text> printed as it is (already worded)."""

    def __init__(self, code: int, text: str = ""):
        super().__init__(text)
        self.code, self.text = code, text


def log(msg: str) -> None:
    sys.stdout.flush()
    print(f"==> {msg}", file=sys.stderr, flush=True)


def die(msg: str) -> NoReturn:
    raise Stop(1, f"{PROG}: {msg}")


def out(text: str = "") -> None:
    """A line on stdout, flushed: what the commands it runs print comes after it."""
    print(text, flush=True)


def q(value: str) -> str:
    """<value> quoted for sh."""
    return "'" + value.replace("'", "'\\''") + "'"


def placeholder(value: str) -> bool:
    return value == "" or "example.com" in value or "<" in value


def is_command(word: str) -> bool:
    return word in COMMANDS


def have_tty() -> bool:
    try:
        with open("/dev/tty"):
            return True
    except OSError:
        return False


def tty_line(prompt: str) -> str:
    """One line from the terminal (empty with none)."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        with open("/dev/tty") as t:
            return t.readline().strip()      # as read -r: surrounding blanks dropped
    except OSError:
        return ""


def ask_yes(question: str) -> bool:
    """True on y/yes, asked on the terminal; no terminal to answer on is a no."""
    if not have_tty():
        print(f"{question} [y/N] (no terminal to answer on: no)", file=sys.stderr, flush=True)
        return False
    return tty_line(f"{question} [y/N] ") in ("y", "Y", "yes")


def words(names: List[str]) -> str:
    return " ".join(names)


def shown(path: str) -> str:
    h = os.environ.get("HOME", "")
    return "~" + path[len(h):] if h and path.startswith(h + "/") else path


def private_dir(path: str) -> None:
    old = os.umask(0o077)
    try:
        os.makedirs(path, exist_ok=True)
    finally:
        os.umask(old)
    os.chmod(path, 0o700)


def write_private(path: str, text: str) -> None:
    old = os.umask(0o077)
    try:
        with open(path, "w") as f:
            f.write(text)
    finally:
        os.umask(old)


# --- the settings files ---

_LINE = re.compile(r"""\s*([A-Za-z_][A-Za-z0-9_]*)=          # NAME=
                       ("([^"\\$`]|\$HOME\b|\$\{HOME\})*"     # "value", $HOME the only expansion
                       |'[^']*'                          # or 'value'
                       |[^\s"'$`;#~]*)                    # or a bare word (no ~: the shell expanded it)
                       (\s+\#.*|\s*)$""", re.X)        # a comment after a blank, as the shell reads one


def read_settings(path: str) -> Dict[str, str]:
    """The NAME="value" settings in <path>, $HOME expanded; anything else stops."""
    found: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        die(f"can't read {shown(path)}: {e}")
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if not m and re.match(r"\s*[A-Za-z_][A-Za-z0-9_]*=~", line):
            die(f"{shown(path)} line {n}: write $HOME, not ~ (got: {line.strip()})")
        if not m:
            die(f"{shown(path)} line {n}: want NAME=\"value\" (got: {line.strip()})")
        if m.group(1) in found:
            die(f"{shown(path)} line {n}: {m.group(1)} is set twice (keep one)")
        raw = m.group(2)
        if raw.startswith("'"):
            value = raw[1:-1]
        else:
            value = raw[1:-1] if raw.startswith('"') else raw
            h = os.environ.get("HOME", "")
            value = value.replace("${HOME}", h).replace("$HOME", h)
        found[m.group(1)] = value
    return found


def save_setting(path: str, key: str, value: str) -> None:
    """KEY="value" in <path>: its first line replaced, else one added at the end."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    line, done = f'{key}="{value}"', False
    for i, old in enumerate(lines):
        if old.lstrip().startswith(key + "="):
            lines[i], done = line, True
            break
    if not done:
        lines.append(line)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log(f'saved {key}="{value}" in {shown(path)}')


# --- the store ---

def _store(fn, *args) -> str:
    try:
        return fn(*args)
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None


def puck_file(puck: str) -> str:
    return os.path.join(_store(home.puck_dir, puck), "puck.conf")


def wifi_file(puck: str) -> str:
    """The box's Wi-Fi list (fleet/appliances/<puck>/wifi.conf), the same one wrt-ctl reads."""
    return _store(home.appliance_wifi, puck)


def gateway_file(puck: str, gw: str) -> str:
    return os.path.join(_store(home.puck_dir, puck), "gateways", f"{gw}.conf")


def pucks() -> List[str]:
    """The configured pucks: appliances with a puck/puck.conf, in the shell's glob order."""
    try:
        names = home.with_role("puck")
    except WgtError as e:
        raise Stop(1, f"{PROG}: {e}") from None
    return sorted(names, key=_glob_key)


def gateways_of(puck: str) -> List[str]:
    d = os.path.join(_store(home.puck_dir, puck), "gateways")
    return sorted((n[:-5] for n in _listing(d) if n.endswith(".conf")), key=_glob_key)


def _listing(d: str) -> List[str]:
    try:
        return [n for n in os.listdir(d) if not n.startswith(".")]
    except OSError:
        return []


def _glob_key(name: str) -> bytes:
    return name.encode()       # sh's glob order with LC_ALL=C; names are a-z, 0-9 and - anyway


# --- ids.sh: the link's names and numbers (its one home, shared with the puck and gateway scripts) ---

class Ids:
    """Runs ids.sh's functions with sh, so tpk-ctl, puck.sh and gateway.sh agree."""

    def __init__(self, here: str):
        self.ids = os.path.join(here, "ids.sh")

    def _sh(self, body: str, **env: str) -> subprocess.CompletedProcess:
        e = dict(os.environ, **env)
        return subprocess.run(["sh", "-c", f'. "$0"; {body}', self.ids], env=e, capture_output=True, text=True)

    def _check(self, r: subprocess.CompletedProcess) -> None:
        if r.returncode:
            raise Stop(r.returncode, r.stderr.rstrip("\n"))

    def link_ids(self, puck: str, link: str, gateway: str = "") -> Dict[str, str]:
        show = "; ".join(f'printf "%s=%s\\n" {v} "${v}"' for v in ID_VARS)
        r = self._sh(f"link_ids && {{ {show}; }}", PUCK_NAME=puck, TPK_LINK=link, GATEWAY_NAME=gateway)
        self._check(r)
        return dict(line.split("=", 1) for line in r.stdout.splitlines())

    def name_ok(self, kind: str, name: str) -> None:
        self._check(self._sh('name_ok "$K" "$N"', K=kind, N=name))

    def gateway_name_ok(self, name: str) -> None:
        self._check(self._sh('gateway_name_ok "$N"', N=name))

    def puck_name_ok(self, name: str) -> None:
        self.link_ids(name, "")


def stop_text(e: WgtError) -> Stop:
    return Stop(1, f"{PROG}: {e}")


def choose(what: str, names: List[str], default: str, hint: str) -> str:
    """One of <names>: the only one; with several a numbered list (<default> on
    Enter), or <default> itself with no terminal, else stop with <hint>."""
    if default and default not in names:
        die(f"the default {what} '{default}' isn't one of: {words(names)}")
    if len(names) == 1:
        return names[0]
    if not have_tty():
        if not default:
            die(f"{hint} (one of: {words(names)})")
        return default
    print(f"Which {what}?", file=sys.stderr)
    for i, n in enumerate(names, 1):
        print(f"  {i}) {n}" + ("  (default)" if n == default else ""), file=sys.stderr)
    answer = tty_line(f"[number or name{', Enter for ' + default if default else ''}]: ") or default
    if not answer:
        die(f"no {what} chosen")
    number = re.fullmatch(r"[0-9]+", answer) is not None
    pick = names[int(answer) - 1] if number and 0 < int(answer) <= len(names) else ("" if number else answer)
    if pick not in names:
        die(f"no {what} '{answer}' (one of: {words(names)})")
    return pick


def shorten(text: str, n: int) -> str:
    return text[:n].rstrip("-")


def jump_code(code: str, puck: str) -> str:
    return code or shorten(puck, 6)


def lan_code(code: str, on: str, jump: str, letter: str) -> str:
    if code:
        return code
    return f"{shorten(jump, 4)}-{letter}" if on == "yes" else ""


def server_of(routing: str, wgt_server: str, ssh: str) -> str:
    return f"wgt:{wgt_server}" if routing == "wgt" else f"ssh:{ssh}"


def dry_run() -> bool:
    """A dry run (TPK_DRY_RUN=1 or WRT_DRY_RUN=1, either tool): shows what would run, changes
    nothing, here or on a box."""
    return bool(os.environ.get("TPK_DRY_RUN") or os.environ.get("WRT_DRY_RUN"))


def valid_psk(pw: str) -> bool:
    return len(pw) == 0 or 8 <= len(pw) <= 63


BANDS = ("@2g", "@5g", "@6g")
# The examples' sample lines with a password (appliances/wifi.conf.example, ap.conf.example):
# one left in a list uncommented would broadcast or join with a password everyone can read.
# (Their open ones, guest:: say, are real names too: those are commented out, not refused.)
EXAMPLE_LINES = ("home-wifi::correct horse battery", "MomsHouse::hunter2hunter2", "MomsHouse-5G::hunter2hunter2")
OPEN_FLAG = "--open"     # wifi add: the network is open (no password asked for)


def network_problem(name: str, pw: str) -> str:
    """Why <name> and <pw> can't be a Wi-Fi network ("" when they can): one rule for a
    list's lines (read_list) and wifi add alike."""
    if not name:
        return "the network name is empty"
    if len(name.encode()) > 32:
        return f"a network name is at most 32 bytes ('{name}' is {len(name.encode())})"
    if any(c in name + pw for c in "\t\r\n"):
        return "a tab or line break can't be part of a network's name or password"
    if not valid_psk(pw):
        return "a Wi-Fi password is 8 to 63 characters (an open network: none)"
    return ""


def wifi_list_or_stop(text: str, file: str, prog: str) -> str:
    """A Wi-Fi list to sync: one with no networks (an unedited example) would take every
    uplink off the box, so it stops; that's said on purpose with wifi remove all."""
    if not text.strip():
        die(f"{shown(file)} lists no networks: a sync would take every one off the box. Nothing was changed "
            f"({prog} wifi remove all does that on purpose)")
    return text


def wifi_password(name: str, open_net: bool) -> str:
    """The password for wifi add <name>: from the terminal without echo, or one line of
    stdin when it isn't one (wifi add <name> < file); never an argument. Empty is never
    taken for an open network: that's said with --open, and then nothing is read. End of
    input with nothing (a closed pipe, < /dev/null, cron) stops."""
    if open_net:
        return ""
    if sys.stdin.isatty():
        import getpass
        pw = getpass.getpass(f"Password for '{name}' (an open network: {OPEN_FLAG} instead): ")
    else:
        line = sys.stdin.readline()
        if not line:
            die(f"no password on stdin for '{name}' (it ended): give one, or {OPEN_FLAG} for an open network")
        pw = line[:-1] if line.endswith("\n") else line
    if not pw:
        die(f"an empty password for '{name}': for an open network, say {OPEN_FLAG}")
    problem = network_problem(name, pw)
    if problem:
        die(problem)
    return pw


def read_list(file: str, missing: str, bands: bool = False) -> str:
    """A box's Wi-Fi list (wifi.conf) or access points (ap.conf, <bands>: a line may end in
    @2g/@5g/@6g, and an ap_radios= line says which radios), checked: "name::password"
    lines (password empty: an open network); # starts a comment. The lines kept, as sent
    to the box. Kept mode 600: it holds passwords.
    <missing>: what to say when there's no such file."""
    if not os.access(file, os.R_OK):
        die(missing)
    os.chmod(file, 0o600)
    kept = []
    with open(file, encoding="utf-8") as f:
        for n, line in enumerate(f.read().splitlines(), 1):
            if not line or line.startswith("#"):
                continue
            where = f"{shown(file)} line {n}"
            if bands and line.startswith("ap_radios="):
                if not re.fullmatch(r"ap_radios=[a-z0-9]+(,[a-z0-9]+)*", line):
                    die(f"{where}: want ap_radios=<radio>[,<radio>] (0,1 or radio0,radio1)")
                kept.append(line)
                continue
            if line in EXAMPLE_LINES:
                die(f"{where}: '{line}' is the example's sample line (its password is published): "
                    "put your own networks in")
            if "::" not in line:
                die(f"{where}: want name::password (password empty for an open network)")
            name, pw = line.split("::", 1)
            if bands and pw.endswith(BANDS):
                pw = pw[:-3]
            problem = network_problem(name, pw)
            if problem:
                die(f"{where}: {problem}")
            kept.append(line)
    return "\n".join(kept)


def ago(seconds: str) -> str:
    if seconds == "none":
        return "never"
    if not seconds.isdigit():
        return seconds
    s = int(seconds)
    if s < 120:
        return f"{s}s ago"
    if s < 7200:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def size(n_text: str) -> str:
    """Bytes, short, as wgt client list shows them: 0, 512B, 330K, 13M, 1.2G."""
    try:
        n = float(n_text or 0)
    except ValueError:
        n = 0.0
    if n >= 1073741824:
        v, u = n / 1073741824, "G"
    elif n >= 1048576:
        v, u = n / 1048576, "M"
    elif n >= 1024:
        return f"{n / 1024:.0f}K"
    else:
        return f"{n:g}B" if n > 0 else "0"
    return f"{v:.1f}{u}" if v < 10 else f"{v:.0f}{u}"


def result(key: str, text: Optional[str]) -> str:
    """The value of the last KEY=<value> line in a script's output."""
    found = ""
    for line in (text or "").splitlines():
        if line.startswith(key + "="):
            found = line[len(key) + 1:]
    return found
