"""Numbered menus for people, one implementation for wgt-ctl, tpk-ctl and wrt-ctl: run with no
arguments at a terminal, a tool opens its menu (each tool says what's in it: its sections of
actions, built from what the store already knows). Every choice is on screen: a number for
each item, a letter for the rest (b back, q quit). The first menu lists topics; each opens
its own short menu of actions, on a cleared screen. An action asks for what it needs, from a
numbered list wherever the choices are known, shows the command it stands for (so the
command line can be learned from it), runs it through the tool's own main, and comes back
to the menu. The command line is unchanged: scripts and agents keep using it."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

Ask = Callable[[str], str]
Choices = Callable[[], List[Tuple[str, str]]]      # (value, what it's shown as)


def out(text: str = "") -> None:
    print(text, flush=True)


def choose(ask: Ask, title: str, options: Sequence[Tuple[str, str]]) -> str:
    """<title>, then each option as "  <key>) <text>"; asked until the answer is one of the
    keys, which it returns."""
    keys = [k for k, _ in options]
    while True:
        out(title)
        for k, text in options:
            out(f"  {k}) {text}")
        a = ask("choose: ").strip().lower()
        if a in keys:
            return a
        out(f"  '{a}' isn't one of the choices ({', '.join(keys)})")


@dataclass
class Pick:
    """One value an action needs: picked from <choices> when given (none: there's nothing to
    pick, said, and the action isn't run), else typed (blank: back)."""
    title: str
    choices: Optional[Choices] = None
    only_one: bool = False                  # with just one choice, it's taken without asking


@dataclass
class Action:
    label: str
    argv: Callable[..., List[str]]          # the picked values -> the command's words
    picks: Sequence[Pick] = field(default_factory=tuple)
    confirm: str = ""                       # asked first (1) yes 2) no), for one that's hard to take back


Section = Tuple[str, List[Action]]


def gather(ask: Ask, picks: Sequence[Pick]) -> Optional[List[str]]:
    """The values for <picks>, asked in turn; None when the person goes back (or there's
    nothing to pick)."""
    values: List[str] = []
    for p in picks:
        if p.choices is None:
            v = ask(f"{p.title} (blank: back): ").strip()
            if not v:
                return None
            values.append(v)
            continue
        found = p.choices()
        if not found:   # said and waited on, or the menu's clear wipes it (and why: a server didn't answer)
            out(f"{p.title}: there's nothing to choose from")
            ask("Enter: back to the menu ")
            return None
        if p.only_one and len(found) == 1:
            values.append(found[0][0])
            continue
        options = [(str(i), label) for i, (_, label) in enumerate(found, 1)] + [("b", "back")]
        k = choose(ask, p.title, options)
        if k == "b":
            return None
        values.append(found[int(k) - 1][0])
    return values


def clear() -> None:
    """A clean screen before each menu, at a terminal (never into a pipe or a test's capture)."""
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[H\033[2J")
        sys.stdout.flush()


def topic_name(head: str) -> str:
    """A section's heading is "<name> — <what's in it>": the topics list shows both, lined up;
    inside a topic its title shows the name."""
    return head.split(" — ", 1)[0]


def run(title: Callable[[], str], sections: Callable[[], List[Section]], main: Callable[[List[str]], int],
        prog: str, ask: Ask, letters: Sequence[Tuple[str, str, Callable[[], object]]] = ()) -> int:
    """The menu loop: <title>, then the topics (<sections>' headings, asked for afresh each
    time round, so a change shows), then <letters> (extra lettered choices: key, text, what it
    does), q quit. A topic opens its own menu of actions (b back to the topics); the screen is
    cleared before each."""
    while True:
        clear()
        heads = [head for head, _ in sections()]
        width = max(len(topic_name(h)) for h in heads)
        options = [(str(i), f"{topic_name(h):<{width}}   {h[len(topic_name(h)) + 3:]}".rstrip())
                   for i, h in enumerate(heads, 1)]
        options += [(k, text) for k, text, _ in letters] + [("q", "quit")]
        k = choose(ask, title(), options)
        if k == "q":
            return 0
        extra = [fn for key, _, fn in letters if key == k]
        if extra:
            extra[0]()
            continue
        if topic(title, sections, heads[int(k) - 1], main, prog, ask) == "q":
            return 0


def topic(title: Callable[[], str], sections: Callable[[], List[Section]], head: str,
          main: Callable[[List[str]], int], prog: str, ask: Ask) -> str:
    """One topic's actions, numbered, then b back and q quit (returned). An action runs
    through <main> (the tool's own, with its words), waits for Enter, and comes back here."""
    while True:
        actions = next((a for h, a in sections() if h == head), [])
        if not actions:
            return "b"
        clear()
        options = [(str(i), a.label) for i, a in enumerate(actions, 1)] + [("b", "back"), ("q", "quit")]
        k = choose(ask, f"{title()}  >  {topic_name(head)}", options)
        if k in ("b", "q"):
            return k
        action = actions[int(k) - 1]
        values = gather(ask, action.picks)
        if values is None:
            continue
        words = action.argv(*values)
        if action.confirm and choose(ask, action.confirm, [("1", "yes"), ("2", "no, back to the menu")]) != "1":
            continue
        out(f"\n$ {prog} {' '.join(quote(w) for w in words)}")
        try:
            rc = main(words)
        except KeyboardInterrupt:
            rc = 130
        sys.stdout.flush()
        sys.stderr.flush()
        out("" if rc == 0 else f"(it ended with exit code {rc})")
        ask("Enter: back to the menu ")


def quote(word: str) -> str:
    import shlex
    return shlex.quote(word)


def can_ask() -> bool:
    """A terminal to ask on (/dev/tty), for `<tool> menu` asked for by name: without one every
    question would read nothing, and the menu would ask for ever."""
    try:
        with open("/dev/tty"):
            return True
    except OSError:
        return False


def at_terminal() -> bool:
    """A person to ask: stdin and stdout are a terminal (a script's run is never a menu), and
    /dev/tty opens (can_ask: with no controlling terminal every answer would be empty, and
    the menu would ask for ever)."""
    return sys.stdin.isatty() and sys.stdout.isatty() and not os.environ.get("WGT_NO_MENU") and can_ask()
