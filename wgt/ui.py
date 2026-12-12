"""Terminal helpers: ages, prompts (yes/no, numbers), numbered menus, and the
clients table's columns (ClientRow; shared by `wgt client list` and
`wgt-ctl clients`)."""

from __future__ import annotations

import time
from typing import List, NamedTuple, Optional, Sequence

from .store import device_of, is_uint, name_warp


def ago(ts: int, now: Optional[float] = None) -> str:
    """Human-readable age of a handshake timestamp; "never" when there's none (the
    device watchdog keeps the newest across wg0 reloading a peer: clients.handshakes)."""
    if not ts:
        return "never"
    d = int((now or time.time()) - ts)
    if d < 120:
        return f"{d}s ago"
    if d < 7200:
        return f"{d // 60}m ago"
    if d < 172800:
        return f"{d // 3600}h ago"
    return f"{d // 86400}d ago"


def size(n: int) -> str:
    """A byte count, short: 0, 512B, 330K, 13M, 1.2G (1024s)."""
    for unit, scale in (("G", 1 << 30), ("M", 1 << 20), ("K", 1 << 10)):
        if n >= scale:
            v = n / scale
            return f"{v:.1f}{unit}" if v < 10 and unit != "K" else f"{v:.0f}{unit}"
    return f"{n}B" if n else "0"


def first_few(items: Sequence[str], sep: str, n: int = 3) -> str:
    """The first <n> of <items>, and how many more there are."""
    return sep.join(items[:n]) + (f" (+{len(items) - n} more)" if len(items) > n else "")


def have_tty() -> bool:
    """True if we can prompt on the terminal (even with stdin redirected)."""
    try:
        with open("/dev/tty"):
            return True
    except OSError:
        return False


def ask(prompt: str, gone: str = "") -> str:
    """Read one line from the terminal (<gone> on EOF or no terminal). Opened
    separately for writing and reading: Python can't open /dev/tty "r+" in
    text mode (it isn't seekable), which used to make every prompt answer ""."""
    try:
        with open("/dev/tty", "w") as out, open("/dev/tty") as inp:
            out.write(prompt)
            out.flush()
            line = inp.readline()
            return line.strip() if line else gone
    except OSError:
        return gone


def say(text: str) -> None:
    """Write to the terminal (menus go there even when stdout is captured)."""
    try:
        with open("/dev/tty", "w") as tty:
            tty.write(text)
    except OSError:
        pass


def yes(question: str, default: bool) -> bool:
    """Ask a yes/no question, its answers numbered (1) yes, 2) no; y and n work too); Enter
    takes <default>, which the prompt names. A terminal that went away (or Ctrl-D) isn't
    Enter: that's no. Anything else is asked again."""
    first = True
    while True:
        say(f"    {question}\n      1) yes\n      2) no\n" if first else "")
        first = False
        reply = ask(f"    choose (Enter: {'1, yes' if default else '2, no'}): ", gone="2").lower()
        if not reply:
            return default
        if reply in ("1", "y", "yes"):
            return True
        if reply in ("2", "n", "no"):
            return False
        say("    1 or 2\n")


def pick_number(prompt: str, count: int) -> Optional[int]:
    """Ask for a number 1..count; None on Enter. Raises ValueError on anything else."""
    reply = ask(prompt)
    if not reply:
        return None
    if not is_uint(reply) or not 1 <= int(reply) <= count:
        raise ValueError(reply)
    return int(reply)


def show_menu(title: str, items: Sequence[str]) -> None:
    """A numbered list on the terminal, under its title (if any)."""
    lines: List[str] = ["", f"  {title}"] if title else [""]
    lines += [f"    {i + 1}) {it}" for i, it in enumerate(items)]
    say("\n".join(lines) + "\n")


def menu(title: str, items: Sequence[str], prompt: str = "Choice") -> Optional[int]:
    """A numbered menu on the terminal; returns the 0-based choice, None on Enter."""
    show_menu(title, items)
    n = pick_number(f"  {prompt} [1-{len(items)}, Enter exits]: ", len(items))
    return None if n is None else n - 1


# --- the clients table (wgt client list, wgt-ctl clients) ---

CLIENT_FMT = "{:<16} {:<24} {:<22} {:<4} {:<15} {:<13} {:<14} {:<7} {:<7} {}"
CLIENT_HEAD = ("DEVICE", "CONFIG", "EXIT", "WARP", "ADDRESS", "STATIC", "LAST HANDSHAKE", "RX", "TX", "ALLOWED IPS")


class ClientRow(NamedTuple):
    """One client in the table; `wgt client list --tsv` prints these fields in order."""

    name: str          # config name, e.g. warp.par-fr.mbp-1
    exit: str          # jump code, or host
    ip: str
    seen: str          # last handshake: "3m ago", "never", "disabled"
    traffic: str       # "rx/tx" as the server counts it, e.g. "330K/75K" (size())
    allowed: str       # "0.0.0.0/0, ::/0"
    exit_label: str = ""   # the jump's full name ("Paris, France")
    static: str = ""       # the device's static address

    def tsv(self) -> str:
        return "\t".join(self)

    @classmethod
    def from_tsv(cls, line: str) -> ClientRow:
        return cls(*(line.split("\t") + [""] * 8)[:8])

    def cells(self) -> Sequence[str]:
        """The table's columns: the device, the config, where it exits (the jump's full
        name), and whether through WARP."""
        return (device_of(self.name), self.name, self.exit_label or self.exit, "on" if name_warp(self.name) else "off",
                self.ip, self.static, self.seen, *(self.traffic.split("/") + [""])[:2], self.allowed)
