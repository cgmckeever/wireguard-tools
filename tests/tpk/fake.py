#!/usr/bin/env python3
"""Stand-ins for the commands tpk-ctl reaches out with: ssh, wgt-ctl, ssh-keygen,
sleep. Installed as links named for each; every call is logged to
$FAKE_DIR/calls.log, and replies come from $FAKE_DIR/replies.json:

  {"probe": {"<ssh target>": rc},                 default 0
   "script": {"<script> <step>": [stdout, rc]},  puck.sh streamed over ssh, or `wgt gateway <step>`
   "wgt": {"<args, space-joined, prefix>": [stdout, rc]},
   "cmd": {"<substring of a remote command>": [stdout, rc]}}

The log names what ran, never the streamed scripts' text: for a script, which one,
its step, and the settings sent ahead of it."""

import json
import os
import re
import shlex
import sys

FAKE = os.environ["FAKE_DIR"]
SSH_ARG_OPTS = {"-o", "-J", "-F", "-i", "-p", "-l", "-b", "-c", "-E", "-L", "-R", "-D", "-S", "-W"}


def replies():
    with open(os.path.join(FAKE, "replies.json"), encoding="utf-8") as f:
        return json.load(f)


def log(line):
    with open(os.path.join(FAKE, "calls.log"), "a", encoding="utf-8") as f:
        f.write(line.rstrip("\n") + "\n")


def lookup(table, key, prefix=False):
    """The reply for <key>: an exact entry, else the longest prefix (prefix) or
    substring one; ("", 0) when none."""
    if key in table:
        return table[key]
    hits = [k for k in table if (key.startswith(k) if prefix else k in key)]
    return table[max(hits, key=len)] if hits else ["", 0]


def script_run(where, remote, data):
    """A puck.sh or router.sh streamed in: log it, answer it."""
    step = " ".join(shlex.split(remote.split(" sh -s -- ", 1)[1])).strip()     # as sh reads it
    name = next((n for n in ("puck.sh", "router.sh") if f"\n# {n} <step>" in data), "?")
    sent = []
    for line in data.splitlines():
        if line.startswith("#"):           # ids.sh starts: the settings are all before it
            break
        m = re.match(r"([A-Z_0-9]+)=(.*)$", line)
        if m and m.group(2) not in ("''", "") and m.group(1) != "CTL_NOW":     # a time: never the same twice
            sent.append(line)
    if not re.search(r"^CTL_NOW=\d{10}$", data, re.M):       # every box's script is sent it
        sent.append("(CTL_NOW not sent)")
    log(f"{where}: {name} {step}" + (f"  [{' '.join(sent)}]" if sent else ""))
    out, rc = lookup(replies()["script"], f"{name} {step}", prefix=True)
    sys.stdout.write(out)
    return rc


def wgt_gateway_run(where, remote, data):
    """`wgt gateway <step>` with its settings on stdin: logged as a script is, answered from
    "script". Anything on stdin but settings (a script streamed after them) is logged, so a
    test sees it."""
    step = " ".join(shlex.split(remote.split(" gateway ", 1)[1])).strip()
    wgt = re.search(r"(\S*/bin/wgt)'? gateway ", remote).group(1).lstrip("'")
    sent, other = [], 0
    for line in data.splitlines():
        m = re.match(r"([A-Z_0-9]+)=(.*)$", line)
        if not m:
            other += 1
        elif m.group(2) not in ("''", ""):
            sent.append(line)
    log(f"{where}: {wgt} gateway {step}" + (f"  [{' '.join(sent)}]" if sent else "")
        + (f"  (+{other} lines that aren't settings)" if other else ""))
    out, rc = lookup(replies()["script"], f"wgt gateway {step}", prefix=True)
    sys.stdout.write(out)
    return rc


def booting(remote):
    """A box's boot id: after a reboot the old boot still answers once, shutting down."""
    f = os.path.join(FAKE, "boot")
    seen = "boot-1"
    if os.path.exists(f):
        with open(f, encoding="utf-8") as was:
            seen = was.read()
    now = "stopping" if remote.endswith("reboot") else "boot-2" if seen == "stopped" else seen
    if remote.endswith("/boot_id"):
        print({"stopping": "boot-1"}.get(now, now))
        now = {"stopping": "stopped"}.get(now, now)
    with open(f, "w", encoding="utf-8") as out:
        out.write(now)
    return 0


def remote_command(where, words):
    """A command run on the puck or the gateway (not a script)."""
    remote = " ".join(words)
    if " sh -s -- " in remote:
        return script_run(where, remote, sys.stdin.read())
    if re.search(r"/bin/wgt'? gateway ", remote):
        return wgt_gateway_run(where, remote, sys.stdin.read())
    if "/usr/local/sbin/tunnel-puck-exit.new" in remote:
        data = sys.stdin.read()
        rules = "iptables" if "iptables -t" in data else "nft" if "nft add" in data else "?"
        log(f"{where}: install tunnel-puck-exit ({rules} rules: {remote.split(' sh -c ')[1]})")
        return 0
    log(f"{where}: {remote}")
    if remote.endswith(("; $S reboot", "/boot_id")):
        return booting(remote)
    out, rc = lookup(replies()["cmd"], remote)
    sys.stdout.write(out)
    return rc


def ssh(args):
    opts, i = [], 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in SSH_ARG_OPTS:
            opts.append(f"{args[i]} {args[i + 1]}")
            i += 2
        else:
            opts.append(args[i])
            i += 1
    target, words = args[i], args[i + 1:]
    alive = {"-o ServerAliveInterval=15", "-o ServerAliveCountMax=8"} <= set(opts)
    opts = [o for o in opts if not o.startswith("-o ServerAlive")]
    shown = " ".join(o for o in opts if not o.startswith("-o UserKnownHostsFile"))
    if words == ["true"]:
        rc = replies()["probe"].get(target, 0)
        log(f"probe {target} ({shown}) -> {rc}")
        return rc
    # Every ssh but a probe has the keepalive (applctl.SSH_KEEPALIVE): said only where it's missing.
    if not alive:
        shown += " no keepalive: hangs if the box goes away"
    log(f"ssh {target} ({shown})")
    return remote_command(f"  on {target}", words)


def wgt_ctl(args):
    server, rest = args[0], args[1:]
    if rest[:1] == ["ssh"]:
        log(f"wgt-ctl {server} ssh")
        return remote_command(f"  on {server}", rest[1:])
    joined = " ".join(rest)
    if "-" in rest:                         # a jump file piped in
        data = sys.stdin.read()
        joined += f"  < {data.strip()}"
    log(f"wgt-ctl {server} {joined}")
    out, rc = lookup(replies()["wgt"], " ".join(rest), prefix=True)
    sys.stdout.write(out)
    return rc


def main():
    me, args = os.path.basename(sys.argv[0]), sys.argv[1:]
    if me == "ssh":
        return ssh(args)
    if me == "wgt-ctl":
        return wgt_ctl(args)
    if me == "ssh-keygen":
        log(f"ssh-keygen {' '.join(a for a in args if not a.startswith('/'))}")
        return 0
    if me == "sleep":
        return 0
    log(f"{me} {' '.join(args)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
