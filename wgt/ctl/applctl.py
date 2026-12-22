"""What the appliance tools (tpk-ctl and wrt-ctl) share, and neither owns: messages and
questions, the settings files (NAME="value" lines, read strictly), the Wi-Fi lists
(wifi.conf, ap.conf) and their passwords, dry runs, and the formatting of sizes and
ages. Each tool's own pieces are in its package (wgt/tpk/, wgt/wrt/); this is below both.
die's messages start with the tool that's running (set_prog, from its main)."""

from __future__ import annotations

import os
import re
import sys
import time
from typing import Dict, List, NoReturn, Optional, Tuple


class Stop(Exception):
    """End the run with <code>, <text> printed as it is (already worded)."""

    def __init__(self, code: int, text: str = ""):
        super().__init__(text)
        self.code, self.text = code, text


def log(msg: str) -> None:
    sys.stdout.flush()
    print(f"==> {msg}", file=sys.stderr, flush=True)


def step_failed(rc: int, what: str) -> Stop:
    """The Stop for a step on a box that failed: which one, and its exit code (the step's own
    message, on stderr, says why). 255 is ssh's own: the box wasn't reached."""
    why = "ssh couldn't reach it, or the connection dropped" if rc == 255 else f"exit {rc}"
    return Stop(rc, f"{_PROG[0]}: {what or 'a step'} failed ({why})")


_PROG = ["wgt"]


def set_prog(name: str) -> None:
    """The tool that's running (tpk-ctl, wrt-ctl): what die's messages start with."""
    _PROG[0] = name


def prog() -> str:
    return _PROG[0]


def die(msg: str) -> NoReturn:
    raise Stop(1, f"{_PROG[0]}: {msg}")


def out(text: str = "") -> None:
    """A line on stdout, flushed: what the commands it runs print comes after it."""
    print(text, flush=True)


def q(value: str) -> str:
    """<value> quoted for sh."""
    return "'" + value.replace("'", "'\\''") + "'"


# On every ssh to a box: one that goes away without closing the connection (a reboot, a pulled
# plug) ends the command, which would otherwise wait for good. A box back up answers the next
# keepalive with a reset, so that's within 15s; one that stays away, within 2 minutes, longer
# than a network or Wi-Fi restart in the middle of a step takes.
SSH_KEEPALIVE = ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8"]


def now_setting() -> str:
    """This computer's time, as the setting sent ahead of a box's script: openwrt-lib.sh's
    sync_clock sets a router with no battery from it."""
    return f"CTL_NOW={int(time.time())}\n"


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
    """True on 1 (or y, yes), asked on the terminal with its answers numbered; Enter, 2, n:
    no; no terminal to answer on is a no."""
    if not have_tty():
        print(f"{question} (no terminal to answer on: no)", file=sys.stderr, flush=True)
        return False
    print(f"{question}\n  1) yes\n  2) no", file=sys.stderr, flush=True)
    while True:
        a = tty_line("choose (Enter: 2, no): ").strip().lower()
        if a in ("1", "y", "yes"):
            return True
        if a in ("", "2", "n", "no"):
            return False
        print("  1 or 2", file=sys.stderr, flush=True)


def pick_one(what: str, names: List[str], default: str, hint: str) -> str:
    """One of <names> (a box, a gateway): the only one; with several a numbered list
    (<default> on Enter), or <default> itself with no terminal, else stop with <hint>.
    tpk-ctl's pucks and gateways, wrt-ctl's routers."""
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


_LINE = re.compile(r"""\s*([A-Za-z_][A-Za-z0-9_]*)=          # NAME=
                       ("([^"\\$`]|\$HOME\b|\$\{HOME\})*"     # "value", $HOME the only expansion
                       |'[^']*'                          # or 'value'
                       |[A-Za-z0-9_.,:/@%+=-]*)          # or a bare word: no ~, no shell metacharacters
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


_SECRET_KEY = re.compile(r"KEY|TOKEN|PSK|PASS|SECRET", re.I)


def setting_line(key: str, value: str) -> str:
    """KEY="value" as read_settings reads it back: double quotes where the value has
    nothing they'd treat specially, else single quotes; a value with both a ' and one of
    \\ " $ ` (or a line break) can't be written so it reads back, and stops."""
    if "\n" in value or "\r" in value:
        die(f"{key}'s value can't hold a line break")
    if not re.search(r'["\\$`]', value):
        return f'{key}="{value}"'
    if "'" not in value:
        return f"{key}='{value}'"
    die(f"{key}'s value has a ' and one of \\ \" $ ` too: no quoting in a settings file reads that back")


def replace_file(path: str, text: str) -> None:
    """<path>'s text replaced whole: written beside it, then renamed over it, so a run that
    stops part-way leaves the old file, never half of the new one. Its mode is kept, and a
    symlink is kept too (its target is what's replaced)."""
    real = os.path.realpath(path)
    mode = os.stat(real).st_mode & 0o777
    new = real + ".new"
    if os.path.lexists(new):
        os.remove(new)                   # left by a run that stopped
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(new, mode)              # whatever the umask
        os.replace(new, real)
    except BaseException:
        if os.path.lexists(new):
            os.remove(new)
        raise


def save_setting(path: str, key: str, value: str) -> None:
    """KEY="value" in <path>: its first line replaced, else one added at the end. The value is
    logged unless the key looks like a secret's (KEY, TOKEN, PSK, PASS, SECRET)."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    line, done = setting_line(key, value), False
    for i, old in enumerate(lines):
        if old.lstrip().startswith(key + "="):
            lines[i], done = line, True
            break
    if not done:
        lines.append(line)
    replace_file(path, "\n".join(lines) + "\n")
    log(f"saved {key} in {shown(path)}" if _SECRET_KEY.search(key) else f"saved {line} in {shown(path)}")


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
    # As a list line it would read as something else: a comment, a disabled network, another
    # split, or a name the box strips.
    if name[0] in "#!" or "::" in name or name != name.strip():
        return (f"'{name}' can't be in a list: a network name can't start with # or !, hold ::, "
                "or start or end with a space")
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
        problem = network_problem(name, "")   # the name's rules, as a password's are checked below
        if problem:
            die(problem)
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


CAPTIVE_LINES = ("captive=on", "captive=off")    # wifi.conf: Travelmate's captive-portal handling
OFF_MARK = "!"     # wifi.conf: a line starting with it is a network kept on the box, never joined


def read_list(file: str, missing: str, bands: bool = False) -> str:
    """A box's Wi-Fi list (wifi.conf: a captive=on|off line too, read by wifi_captive and
    not sent in the list; a line starting with ! is a network that's off: saved, never
    joined, sent as it is) or access points (ap.conf, <bands>: a line may end in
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
            if not bands and line.startswith("captive="):
                if line not in CAPTIVE_LINES:
                    die(f"{where}: want captive=on or captive=off")
                continue
            plain = line[1:] if not bands and line.startswith(OFF_MARK) else line
            if plain in EXAMPLE_LINES:
                die(f"{where}: '{plain}' is the example's sample line (its password is published): "
                    "put your own networks in")
            if "::" not in plain:
                die(f"{where}: want name::password (password empty for an open network)")
            name, pw = plain.split("::", 1)
            if bands and pw.endswith(BANDS):
                pw = pw[:-3]
            problem = network_problem(name, pw)
            if problem:
                die(f"{where}: {problem}")
            kept.append(line)
    return "\n".join(kept)


def wifi_captive(file: str) -> str:
    """Travelmate's captive-portal handling for a box, from its wifi.conf's captive= line
    (the last one): "1" (on: also with no such line or no file) or "0" (captive=off)."""
    if not os.access(file, os.R_OK):
        return "1"
    with open(file, encoding="utf-8") as f:
        said = [line for line in f.read().splitlines() if line.startswith("captive=")]
    return "0" if said and said[-1] == "captive=off" else "1"


def with_lib(text: str, scripts: str, names: Tuple[str, ...]) -> str:
    """<text> (a script installed on an OpenWrt box, which runs without openwrt-lib.sh) with
    each of openwrt-lib.sh's functions <names> put in at its "# @<name without owrt_>@"
    line: those rules keep their one home there. <scripts>: openwrt-lib.sh's folder."""
    with open(os.path.join(scripts, "openwrt-lib.sh"), encoding="utf-8") as f:
        lib = f.read()
    for name in names:
        start = lib.index(f"{name}() {{")
        text = text.replace(f"# @{name[len('owrt_'):]}@\n", lib[start:lib.index("\n}\n", start) + 3], 1)
    return text


def ago(seconds: str) -> str:
    """A handshake's age, short. The CLI's is the source of truth: the LuCI pages' ago() and
    size() (routers/openwrt/scripts/luci/wrt.js, tunnel-puck/scripts/luci/tunnel-puck.js)
    are kept in step with this and size() by hand."""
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


def watch(draw, title: str, args: List[str]) -> None:
    """draw() (what one status prints, as text), redrawn every <seconds> (args[0], default 5)
    on the terminal's other screen until Ctrl-C; a round that fails shows what it said."""
    import signal
    import time
    every = args[0] if args else "5"
    if len(args) > 1 or not re.fullmatch(r"[0-9]+", every) or int(every) == 0:
        die("status --watch [seconds]: a whole number of seconds")

    def leave(*_):   # SIGTERM: gone at once, the terminal's own screen back
        os.write(1, b"\033[?1049l")
        os._exit(0)
    # Ctrl-C ends the watch, not the program: a menu that ran it comes back.
    was_int = signal.signal(signal.SIGINT, signal.default_int_handler)
    was_term = signal.signal(signal.SIGTERM, leave)
    sys.stdout.write("\033[?1049h")
    try:
        while True:
            try:
                text = draw()
            except Stop as e:
                text = e.text
            except Exception as e:                      # noqa: BLE001 (a round that fails still draws)
                text = str(e)
            sys.stdout.write(f"\033[H\033[2J{text.rstrip()}\n\033[2m{title}, {time.strftime('%H:%M:%S')}: "
                             f"every {every}s  Ctrl-C quits\033[0m\n")
            sys.stdout.flush()
            time.sleep(int(every))
    except KeyboardInterrupt:   # Ctrl-C: back to whoever ran it (a menu comes back)
        pass
    finally:
        signal.signal(signal.SIGINT, was_int or signal.SIG_DFL)
        signal.signal(signal.SIGTERM, was_term or signal.SIG_DFL)
        sys.stdout.flush()
        os.write(1, b"\033[?1049l")


# The uplink, as status and the OpenWrt pages say it (luci/wrt.js, luci/tunnel-puck.js:
# uplinkWords, kept in step by hand): which kind it is, then the device, so phy0-sta0
# reads as Wi-Fi.
WIFI_DEVICE = re.compile(r"^(phy[0-9]+-sta[0-9]+|wlan[0-9]+|wlp)")


def uplink_words(dev: str, port: str = "") -> str:
    if not dev:
        return "none"
    if WIFI_DEVICE.match(dev):
        return f"Wi-Fi ({dev})"
    if dev.startswith(("eth", "en")) or port in ("wan", "wanport"):
        return f"the ethernet port ({dev})"
    return dev


# The one ethernet port set as an uplink (owrt-port's PRIORITY), as port, status and the
# pages say it (portRole there): set as one is not the same as in use, which uplink_words says.
PORT_AS_UPLINK = {"low": "a WAN uplink, behind Wi-Fi (priority low): used when Wi-Fi isn't connected",
                  "high": "a WAN uplink, ahead of Wi-Fi (priority high)"}
