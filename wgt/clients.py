"""`wgt client ...`: a client is a device; it has one tunnel config per exit
and WARP choice, each with its own keypair, preshared key and address, at
/etc/wireguard/clients/<server>.<name>.conf. The name says the way out:
[warp.][<jump>.]<device>. With <jump> it exits through that jump, without
through this server; with warp through a WARP of ours, without straight out.
Changes apply live; other configs stay connected."""

from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING, List, Optional, Set, Tuple

from . import devices, live, logview, net, ops, render, rules, store, system, ui, units
from .const import DEVICE_ACTIVE, client_conf_name
from .errors import WgtError

if TYPE_CHECKING:
    from .ctx import Ctx

# --- helpers ---

def client_conf(ctx: Ctx, name: str) -> str:
    """Where client <name>'s config lives: <server>.<name>.conf."""
    return ctx.paths.client_conf(ctx.cfg.SERVER_NAME, name)


def valid_name(name: str) -> None:
    """Raise if <name> isn't a valid client name (the rule: store.valid_client_name)."""
    why = store.valid_client_name(name)
    if why:
        raise WgtError(why)


def new_name(ctx: Ctx, name: str, renaming: str = "") -> None:
    """A name a command is about to create: valid, its device not starting with - (the
    command line would read it as an option), and not one that differs from an existing
    device only in case (on a Mac's disk, where wgt-ctl keeps the copies, they'd be one)."""
    valid_name(name)
    device = store.device_of(name)
    if device.startswith("-"):
        raise WgtError(f"a device name can't start with -: '{name}'")
    for c in ctx.snap.clients:
        other = store.device_of(c.name)
        if other == renaming:
            continue        # the device being renamed (Phone -> phone fixes a clash)
        if other != device and other.lower() == device.lower():
            raise WgtError(f"'{device}' differs from the device '{other}' only in case: use '{other}', or "
                           "another name (on a Mac they'd be one folder)")


def allowed_list(value: str) -> str:
    """--allowed-ips as a comma list without spaces."""
    return re.sub(r"\s", "", value)


def next_free_ip(ctx: Ctx, planned: List[str]) -> str:
    """First unused host address (the server takes .1). Addresses handed out
    earlier in this run count as used (a dry run writes nothing)."""
    used = {ctx.cfg.server_ip, *(c.ip for c in ctx.snap.clients), *planned}
    for n in range(ctx.cfg.first_host, ctx.cfg.last_host + 1):
        ip = net.int2ip(n)
        if ip not in used:
            planned.append(ip)
            return ip
    raise WgtError(f"no free addresses left in {ctx.cfg.WG_SUBNET}")


def pick_client(ctx: Ctx, verb: str) -> str:
    """No name given: a numbered list of clients to pick from (needs a terminal)."""
    clients = sorted(ctx.snap.clients, key=lambda c: store.device_key(c.name))
    if not clients:
        raise WgtError("no configs yet (add one: wgt client add <device>)")
    if not ui.have_tty() or ctx.args.yes:
        raise WgtError(f"usage: wgt client {verb} <config>")
    try:
        i = ui.menu("", [f"{c.name:<24} {way_out(ctx, c.name):<32} {c.ip}" for c in clients],
                    f"{verb.capitalize()} which client? (number or name)")
    except ValueError as e:
        if ctx.snap.client(str(e)):
            return str(e)
        raise WgtError(f"no config '{e}'") from None
    if i is None:
        raise WgtError("no config chosen")
    return clients[i].name


def pick_exits(ctx: Ctx, name: str) -> List[str]:
    """Ask which exit(s) a new client gets: codes, "host" (the WireGuard server itself) being the default."""
    codes = [e.code for e in ctx.snap.exits]
    items = [f"{store.HOST_EXIT:<6} {ctx.cfg.SERVER_NAME} itself (default)"]
    items += [f"{e.code:<6} {e.label}" for e in ctx.snap.exits]
    ui.show_menu(f"Exit for {name}:", items)   # several may be picked: not ui.menu
    reply = ui.ask("  Exit [Enter = 1 (host); several: 1,2]: ")
    if not reply:
        return [store.HOST_EXIT]
    out = []
    for part in reply.replace(",", " ").split():
        if not store.is_uint(part):
            out.append(part)
        elif 1 <= int(part) <= len(items):
            out.append(store.HOST_EXIT if int(part) == 1 else codes[int(part) - 2])
        else:
            raise WgtError(f"no exit number {part}")
    if not out:
        raise WgtError("no exit chosen")
    return out


def fetch_hint(ctx: Ctx, conf: str) -> None:
    """How to copy a config to your own machine (WGT_SSH_TARGET, set by wgt-ctl,
    is the login that machine uses for this server)."""
    ep = ctx.cfg.values.get("ENDPOINT") or store.state_get(ctx.snap.state, "ENDPOINT")
    target = os.environ.get("WGT_SSH_TARGET") or f"root@{ep or '<server>'}"
    ctx.out.info(f"fetch it with: scp {target}:{conf} .")


def qr_data(text: str) -> str:
    """Config lines that matter, without comments or padding, for a smaller QR code."""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*(#|$)", line):
            continue
        line = re.sub(r"\s*=\s*", "=", line, count=1)
        out.append(re.sub(r",\s+", ",", line))
    return "\n".join(out) + "\n"


def show_qr(ctx: Ctx, conf: str) -> None:
    """The config as a terminal QR code (it holds the private key). In iTerm2 or
    WezTerm it is drawn as a QR_WIDTH-cell-wide image, streamed so the key
    never touches disk; QR_WIDTH=0 forces text."""
    width = os.environ.get("QR_WIDTH", "32")
    if not shutil.which("qrencode"):
        raise WgtError("qrencode not installed")
    if not store.is_uint(width):
        raise WgtError(f"QR_WIDTH must be a number of terminal columns: '{width}'")
    ctx.out.warn("this QR code contains the device's private key")
    data = qr_data(store.read_text(conf) or "")
    term = f"{os.environ.get('LC_TERMINAL', '')} {os.environ.get('TERM_PROGRAM', '')}"
    inline = re.search(r"iTerm2|iTerm\.app|WezTerm", term) and not os.environ.get("TMUX")
    if int(width) > 0 and sys.stdout.isatty() and inline:
        p = subprocess.run(["qrencode", "-t", "PNG", "-s", "4", "-m", "2", "-o", "-"], input=data.encode(),
                           stdout=subprocess.PIPE)
        if p.returncode != 0:
            raise WgtError("qrencode failed")
        png = p.stdout
        sys.stdout.write(f"\033]1337;File=inline=1;width={width};preserveAspectRatio=1:"
                         f"{base64.b64encode(png).decode()}\a\n")
        sys.stdout.flush()
    else:
        sys.stdout.write(ctx.runner.query(["qrencode", "-t", "ansiutf8", "-m", "1"], input=data))


def issue_client(ctx: Ctx, name: str, ip: str, allowed: str, endpoint: str, old_pub: str = "") -> None:
    """Generate keys for <name> at <ip>, write its config (pointing at
    <endpoint>, from ops.resolve_endpoint), update clients.db, wg0.conf and the
    live interface (<old_pub> is replaced). A jump client's routing rules
    go in before its peer, so its first packets can't leave through the
    default exit."""
    if not endpoint:
        raise WgtError("no endpoint saved (wgt setup --endpoint <ip-or-host>)")
    conf = client_conf(ctx, name)
    if ctx.runner.dry_run:
        ctx.out.info(f"[dry-run] would generate a keypair + preshared key, write {conf} (mode 600),")
        ctx.out.info(f"[dry-run] and add the peer to {ctx.cfg.wg_conf} and live {ctx.cfg.WG_IF} "
                     f"(AllowedIPs {render.spaced(allowed)})")
        return
    os.makedirs(ctx.paths.client_dir, mode=0o700, exist_ok=True)
    os.makedirs(ctx.paths.psk_dir, mode=0o700, exist_ok=True)
    priv = ctx.runner.query(["wg", "genkey"]).strip()
    pub = ctx.runner.query(["wg", "pubkey"], input=priv + "\n").strip()
    psk = ctx.runner.query(["wg", "genpsk"]).strip()
    if not (priv and pub and psk):
        raise WgtError("could not generate keys (is wireguard-tools installed?)")
    server_pub = (store.read_text(ctx.paths.server_pub) or "").strip()
    # Render first: a template error must stop us before anything is written.
    content = render.render_client_conf(ctx.cfg, ctx.snap, name, ip, priv, server_pub, psk,
                                        endpoint, allowed)
    ctx.files.write(ctx.paths.psk(name), 0o600, psk + "\n")
    ctx.files.write(conf, 0o600, content)
    entry = store.Client(name, ip, pub, allowed)
    ops.save_client(ctx, entry)
    ops.write_wg_conf(ctx)
    apply_peer(ctx, entry, old_pub)
    hand_over(ctx, conf)
    if old_pub:
        # A rotate: the old private and preshared keys go, change copies included. (wg0.conf's
        # own change copies keep the old preshared key until they're pruned.)
        ctx.files.drop_copies(conf)
        ctx.files.drop_copies(ctx.paths.psk(name))


def ensure_jump_live(ctx: Ctx, c: store.Client) -> None:
    """A jump config without WARP rides the jump tunnel directly: make sure its
    table routes and NAT are live (idempotent), even on a wg0 still running
    hooks from before WARP-off clients existed (pulled, not yet restarted)."""
    e = ctx.snap.exit(c.exit) if c.exit else None
    if e is None or store.name_warp(c.name) or not ops.wg_up(ctx):
        return
    ctx.runner.sh_lines(rules.jump_table_cmds(ctx.cfg, e))
    ctx.runner.sh_lines(rules.ipt_cmds(rules.exit_ipt_rules(ctx.cfg, e), up=True))
    if units.ufw_recorded(ctx):
        units.open_firewall(ctx, rules.out_ifs(ctx.cfg, ctx.pub_if, ctx.snap.exits))


def apply_peer(ctx: Ctx, entry: store.Client, old_pub: str) -> None:
    """Make the live wg0 match a new or re-keyed client (wg0.conf is already
    written): its exit rules first, then its peer, replacing <old_pub>. A
    disabled client gets no peer."""
    up = ops.wg_up(ctx)
    disabled = ctx.snap.is_disabled(entry.name)
    if up:
        ensure_jump_live(ctx, entry)
        ctx.runner.sh_lines(rules.client_rule_cmds(ctx.cfg, ctx.snap, entry, up=True))
        if old_pub and (old_pub != entry.pub or disabled):
            ops.remove_live_peer(ctx, old_pub)
    if disabled:
        ctx.out.info(f"'{entry.name}' is disabled; the new config works once enabled "
                     f"(wgt client enable {entry.name})")
    elif up:
        ops.add_live_peer(ctx, entry.name, entry.pub, entry.ip)
    else:
        ctx.out.warn(f"{ctx.cfg.WG_IF} is not up; the peer is in {ctx.cfg.wg_conf} and loads when it starts")
    if up:
        _drop_unknown_peers(ctx)


def _drop_unknown_peers(ctx: Ctx) -> None:
    """clients.db decides who's connected. A rotate that stopped after saving has
    lost the old key's name, and that key must not stay connected."""
    want = {c.pub for c in ctx.snap.clients if not ctx.snap.is_disabled(c.name)}
    for pub in live.peers(ctx.runner, ctx.cfg.WG_IF):
        if pub not in want:
            ops.remove_live_peer(ctx, pub)
            ctx.out.info(f"removed a peer {ctx.cfg.WG_IF} shouldn't have")


def hand_over(ctx: Ctx, conf: str) -> None:
    """Show the new config's QR code (by default when a person is watching;
    --qr forces it, --no-qr skips it) and how to fetch the file."""
    qr = ctx.args.qr
    if qr or (qr is None and sys.stdout.isatty()):
        if qr or shutil.which("qrencode"):
            show_qr(ctx, conf)
        else:
            ctx.out.warn("qrencode not installed; no QR code")
    ctx.out.line()
    ctx.out.info(f"config: {conf}")
    fetch_hint(ctx, conf)


# --- the clients table (client list, status) ---

def client_rows(ctx: Ctx) -> List[ui.ClientRow]:
    """A table row per client, in clients.db order."""
    hs = live.last_handshakes(ctx.runner, ctx.cfg.WG_IF, ctx.paths.handshake_db)
    tx = live.transfers(ctx.runner, ctx.cfg.WG_IF)
    now = ctx.clock()
    rows = []
    for cl in ctx.snap.clients:
        seen = "disabled" if ctx.snap.is_disabled(cl.name) else ui.ago(hs.get(cl.pub, 0), now)
        rx_b, tx_b = tx.get(cl.pub, (0, 0))
        rows.append(ui.ClientRow(cl.name, exit_short(cl.name), cl.ip, seen,
                                 f"{ui.size(rx_b)}/{ui.size(tx_b)}", render.spaced(cl.allowed),
                                 exit_label(ctx, cl.name), devices.static_of(ctx, cl.name)))
    return rows


def exit_short(name: str) -> str:
    """Where a config exits, as a code: its jump's, or host."""
    return store.client_exit(name) or store.HOST_EXIT


def exit_label(ctx: Ctx, name: str) -> str:
    """Where a config exits, for people: host:<this server's location> or
    jump:<the jump's label> (given at jump add, e.g. "Paris, France")."""
    code = store.client_exit(name)
    return ctx.snap.jump_label(code) if code else ctx.snap.host_label()


def way_out(ctx: Ctx, name: str) -> str:
    """Exit and WARP in a few words: "Paris, France, through WARP"."""
    return f"{exit_label(ctx, name)}, {'through WARP' if store.name_warp(name) else 'no WARP'}"


def clients_table(ctx: Ctx, prefix: str = "", numbered: bool = True) -> Tuple[List[str], List[str]]:
    """The clients table's lines, device first (the exit is its own column), and
    the full client names in the order shown."""
    number = f"{'#':>3} " if numbered else ""
    lines = [prefix + number + ui.CLIENT_FMT.format(*ui.CLIENT_HEAD)]
    rows = sorted(client_rows(ctx), key=lambda row: store.device_key(row.name))
    for i, row in enumerate(rows, 1):
        number = f"{i:>3} " if numbered else ""
        lines.append(prefix + number + ui.CLIENT_FMT.format(*row.cells()))
    return lines, [row.name for row in rows]


def print_clients(ctx: Ctx, prefix: str = "", numbered: bool = True) -> List[str]:
    """Print the clients table; returns the full client names in the order shown."""
    lines, names = clients_table(ctx, prefix, numbered)
    for line in lines:
        ctx.out.line(line)
    return names


# --- commands ---

def warp_choices(value: str) -> List[bool]:
    """--warp as the WARP settings to make configs for: both by default."""
    if value in ("on", "off"):
        return [value == "on"]
    return [False, True]


def cmd_add(ctx: Ctx, words: List[str]) -> None:
    """add <device> [--exit host|<code>[,...]] [--warp on|off]: one config per
    exit (host = the WireGuard server itself, the default; asks when jumps
    exist) and WARP setting (both by default), named [warp.][<jump>.]<device>.
    A full config name (warp.par-fr.tablet) adds just that one."""
    usage = "wgt client add <device|config> [--exit host|<jump>[,...]] [--warp on|off|on,off]"
    if not words:
        raise WgtError(f"usage: {usage}")
    ops.no_more_words(words[1:], usage)
    name = words[0]
    new_name(ctx, name)
    code0, warp0, base = store.split_name(name)
    exit_codes = ctx.args.exit_codes
    warps = warp_choices(ctx.args.warp)
    if name != base:
        if exit_codes or ctx.args.warp:
            raise WgtError(f"'{name}' is a full config name: leave out --exit and --warp "
                           f"(or give the device, {base}, with them)")
        exit_codes, warps = code0 or store.HOST_EXIT, [warp0]
    if not exit_codes and ctx.snap.exits and not ctx.args.yes and not ctx.runner.dry_run and ui.have_tty():
        # Asked before the lock: the watchdogs skip every run while it's held, and a menu
        # may wait. The codes are checked against exits.db under it, below.
        exit_codes = ",".join(pick_exits(ctx, base))
    ops.take_lock(ctx)
    ops.require_server(ctx)
    if exit_codes:
        codes = exit_codes.replace(",", " ").split()
    else:
        codes = [store.HOST_EXIT]
        if not ctx.snap.exits:
            ctx.out.info("no jumps on this server: its configs exit from this server "
                         "(add one: wgt jump add <code> <wg.conf>)")
    uniq: List[str] = []
    for code in codes:
        if code != store.HOST_EXIT and ctx.snap.exit(code) is None:
            raise WgtError(f"no jump '{code}' on this server (see: wgt jump list)")
        if code not in uniq:
            uniq.append(code)
    plain_only = [code for code in uniq if code != store.HOST_EXIT and ctx.snap.exit_routes(code)]
    if plain_only and warps == [True]:
        refuse_warp_on_routes_only(ctx, plain_only[0])
    if ctx.args.groups:
        store.parse_groups(ctx.args.groups)   # refused before anything is written
    endpoint = ops.resolve_endpoint(ctx)
    devices.ensure_number(ctx, base)
    devices.ensure_groups(ctx, base)
    planned: List[str] = []
    for code in plain_only:
        if True in warps:
            ctx.out.info(f"jump '{code}' is routes-only: just {store.config_name(code, False, base)} (WARP off)")
    try:
        for code in uniq:
            for warp in warps:
                if warp and code in plain_only:
                    continue
                add_one(ctx, store.config_name("" if code == store.HOST_EXIT else code, warp, base), planned,
                        endpoint)
    except BaseException:
        # A device that got no config (no free address, say, or Ctrl-C) mustn't keep the number:
        # no list shows it, and it would turn away the fleet's next device given that number.
        with contextlib.suppress(Exception):   # the add's own error is the one to show
            devices.drop_if_unused(ctx, base)
        raise
    if ctx.snap.device_groups(base):
        devices.apply_now(ctx)   # its new configs get what its groups allow


def refuse_warp_on_routes_only(ctx: Ctx, code: str) -> None:
    """A routes-only jump's configs have WARP off: the jump carries only its subnets."""
    raise WgtError(f"jump '{code}' is routes-only (it carries {','.join(ctx.snap.exit_routes(code))}): its configs "
                   f"have WARP off ({code}.<device>; leave out --warp, or --warp off)")


def add_one(ctx: Ctx, name: str, planned: List[str], endpoint: str) -> None:
    """Add one config (skipped if it exists); its name says its exit and WARP."""
    existing = ctx.snap.client(name)
    if existing:
        ctx.out.info(f"'{name}' already exists ({existing.ip}); config: {client_conf(ctx, name)}")
        ctx.out.info(f"use 'wgt client rotate {name}' to issue new keys")
        # An earlier add may have stopped after saving it: finish that.
        ops.write_wg_conf(ctx)
        apply_peer(ctx, existing, "")
        return
    ip = next_free_ip(ctx, planned)
    ctx.runner.step(f"Add config '{name}' at {ip} ({way_out(ctx, name)})",
                    f"wgt client remove {name}")
    issue_client(ctx, name, ip, allowed_list(ctx.cfg.CLIENT_ALLOWED_IPS), endpoint)
    tunnel = client_conf_name(ctx.cfg.SERVER_NAME, name)[:-len(".conf")]   # the app names it after the file
    if len(tunnel) > 15:
        ctx.out.info(f"note: Android's WireGuard app takes tunnel names up to 15 characters; '{tunnel}' is "
                     f"{len(tunnel)}, so shorten it when importing there")


def existing(ctx: Ctx, name: str) -> store.Client:
    """Config <name>'s entry; refused if there's none."""
    c = ctx.snap.client(name)
    if c is None:
        raise WgtError(f"no config '{name}' (see: wgt client list)")
    return c


def get_name(ctx: Ctx, words: List[str], verb: str) -> str:
    """The one client name a command takes, or the picker if none was given."""
    ops.no_more_words(words[1:], f"wgt client {verb} <config>")
    name = words[0] if words else pick_client(ctx, verb)
    valid_name(name)
    return name


def cmd_rotate(ctx: Ctx, words: List[str]) -> None:
    """New keys for an existing client: same address and exit, old config stops working."""
    name = get_name(ctx, words, "rotate")
    ops.lock_unless_asking(ctx)
    ops.require_server(ctx)
    c = existing(ctx, name)
    # Keep the client's own AllowedIPs unless --allowed-ips was given.
    allowed = allowed_list(ctx.cfg.CLIENT_ALLOWED_IPS)
    if ctx.cfg.sources.get("CLIENT_ALLOWED_IPS") not in ("flag", "env") and c.allowed:
        allowed = c.allowed
    endpoint = ops.resolve_endpoint(ctx)
    ctx.runner.step(f"Rotate keys for '{name}' ({c.ip}); its current config stops working",
                    "none (old keys are discarded)")
    ops.confirm_then_lock(ctx, f"Rotate keys for {name}?")
    issue_client(ctx, name, c.ip, allowed, endpoint, c.pub)
    ops.set_resend(ctx, [name], False)   # its new config, new keys, goes to the device whatever its header was


def removal_targets(name: str, directory: str) -> List[str]:
    """Which files in <directory> belong to client <name>: <server>.<name>.conf
    (under any server name: the server may have been renamed) and its change
    copies. The part before ".<name>.conf" must be a server name (no dot), so
    removing "laptop" leaves "<server>.par-fr.laptop.conf"."""
    if not os.path.isdir(directory):
        return []
    out = []
    for f in sorted(os.listdir(directory)):
        tail = f".{name}.conf"
        i = f.find(tail)
        if i <= 0:
            continue
        rest = f[i + len(tail):]
        if (rest == "" or (rest.startswith(".") and rest.endswith(".bak"))) and "." not in f[:i]:
            out.append(os.path.join(directory, f))
    return out


def _left_behind(ctx: Ctx, name: str) -> bool:
    """Files of a config that's no longer in clients.db: a remove that stopped."""
    return bool(removal_targets(name, ctx.paths.client_dir)) or os.path.exists(ctx.paths.psk(name)) \
        or ctx.snap.is_disabled(name) or name in ctx.snap.resend \
        or f"\n# {name}\n" in (ctx.files.read(ctx.cfg.wg_conf) or "")


def _drop_left_rules(ctx: Ctx, name: str) -> None:
    """A remove that stopped before wg0.conf was rewritten, then a wg0 restart: its PostUp
    put the config's rules back (and its peer: _drop_unknown_peers). Nothing else takes
    them out, and a new config given its address would leave by them."""
    ip = render.wg_conf_address(ctx.files.read(ctx.cfg.wg_conf) or "", name)
    if not ip or not ops.wg_up(ctx) or not ctx.cfg.first_host <= net.ip2int(ip) <= ctx.cfg.last_host:
        return
    was = store.Client(name, ip, "")
    left = rules.client_rules(ctx.cfg, ctx.snap, was)
    # A config at that address now, with the same way out, has these very rules.
    if any(c.ip == ip and rules.client_rules(ctx.cfg, ctx.snap, c) == left for c in ctx.snap.clients):
        return
    ctx.runner.sh_lines(rules.client_rule_cmds(ctx.cfg, ctx.snap, was, up=False))


def cmd_remove(ctx: Ctx, words: List[str]) -> None:
    """Remove a client: peer (live and wg0.conf), routing rules, keys and config."""
    name = get_name(ctx, words, "remove")
    ops.lock_unless_asking(ctx)
    c = ctx.snap.client(name)
    if c is not None:
        ctx.runner.step(f"Remove config '{name}' ({c.ip})", f"wgt client add {name} (issues new keys)")
        ops.confirm(ctx, f"Remove {name}?")
    ops.lock_as_seen(ctx)
    if c is None and not _left_behind(ctx, name):
        ctx.out.info(f"no config '{name}'")
        return
    if c is not None:
        # Peer first, then its exit rules: no packet of it may fall back to the default exit.
        if ops.wg_up(ctx):
            ops.remove_live_peer(ctx, c.pub)
            ctx.runner.sh_lines(rules.client_rule_cmds(ctx.cfg, ctx.snap, c, up=False))
        ops.remove_client(ctx, name)
    else:
        ctx.out.info(f"finishing an earlier remove of '{name}'")
        _drop_left_rules(ctx, name)   # before wg0.conf, which still names its address, is rewritten
    if ctx.snap.is_disabled(name):
        ops.set_disabled(ctx, name, False)
    ops.set_resend(ctx, [name], False)
    # Before the files go: once they're gone, a re-run finds nothing left to finish.
    devices.drop_if_unused(ctx, store.device_of(name))
    # Not set up (after rollback): the next setup rebuilds wg0.conf from clients.db.
    if ops.is_set_up(ctx):
        ops.write_wg_conf(ctx)
        # A remove stopped before wg0.conf was rewritten leaves the peer in it: a wg0
        # restart before this re-run put it back live, and the device would keep its way in.
        if ops.wg_up(ctx):
            _drop_unknown_peers(ctx)
    else:
        ctx.out.info(f"server not set up; {ctx.cfg.wg_conf} is rebuilt at the next setup")
    # The config (under any of its names), its preshared key and every copy
    # of them hold this client's secrets.
    files = []
    for d in (ctx.paths.client_dir, ctx.files.copies_dir(ctx.paths.client_dir)):
        files += removal_targets(name, d)
    ctx.files.remove(*files)
    # forget: the file, its change copies and its backup record (nothing for rollback to restore).
    ctx.files.forget(client_conf(ctx, name))
    ctx.files.forget(ctx.paths.psk(name))
    # Its address can be reused: a new config there mustn't inherit what this one was allowed.
    if ops.is_set_up(ctx):
        devices.apply_now(ctx)


def cmd_rename(ctx: Ctx, words: List[str]) -> None:
    """Rename a client, keeping its keys and address (the device's config keeps
    working; only its file name and comments change). A new <code>. prefix
    moves it to that exit."""
    usage = "wgt client rename <name> <new-name>"
    if len(words) < 2:
        raise WgtError(f"usage: {usage}")
    ops.no_more_words(words[2:], usage)
    old, new = words[0], words[1]
    valid_name(old)
    new_name(ctx, new)
    ops.take_lock(ctx)
    ops.require_server(ctx)
    rename_config(ctx, old, new)
    old_device, new_device = store.device_of(old), store.device_of(new)
    if old_device != new_device:
        devices.config_renamed(ctx, old_device, new_device)
        devices.apply_now(ctx)   # the config now has the other device's number and groups


def rename_config(ctx: Ctx, old: str, new: str) -> None:
    """Rename one config (the lock is held); its device's number is the caller's."""
    c = ctx.snap.client(old)
    if c is None:
        moved = ctx.snap.client(new)
        if moved is None:
            raise WgtError(f"no config '{old}' (see: wgt client list)")
        # An earlier rename stopped after saving: its old name's rules and files are left.
        ctx.out.info(f"finishing an earlier rename of '{old}' to '{new}'")
        was = store.Client(old, moved.ip, moved.pub, moved.allowed)
        _after_rename(ctx, old, moved, rules.client_rules(ctx.cfg, ctx.snap, was))
        return
    if ctx.snap.client(new):
        raise WgtError(f"a config '{new}' already exists")
    code = store.client_exit(new)
    if code and ctx.snap.exit(code) is None:
        raise WgtError(f"no jump '{code}' on this server (see: wgt jump list)")
    if code and store.name_warp(new) and ctx.snap.exit_routes(code):
        refuse_warp_on_routes_only(ctx, code)
    conf, newconf = client_conf(ctx, old), client_conf(ctx, new)
    text = store.read_text(conf)
    if text is None:
        raise WgtError(f"no config for '{old}' ({conf})")
    psk = store.read_text(ctx.paths.psk(old)) or ""
    if not psk.strip():
        raise WgtError(f"'{old}' has no preshared key ({ctx.paths.psk(old)}); rotate it instead")
    new_c = store.Client(new, c.ip, c.pub, c.allowed)
    ctx.runner.step(f"Rename '{old}' to '{new}' (same keys and address; {way_out(ctx, new)})",
                    f"wgt client rename {new} {old}")
    ctx.files.write(newconf, 0o600, render.with_client_name(ctx.cfg, ctx.snap, text, new))
    ctx.files.write(ctx.paths.psk(new), 0o600, psk)
    old_rules = rules.client_rules(ctx.cfg, ctx.snap, c)
    # In this order, a stop at any point keeps a disabled config disabled.
    if ctx.snap.is_disabled(old):
        ops.set_disabled(ctx, new, True)
    held = store.parse_disabled(ctx.files.read(ctx.paths.disabled_all_db))
    if old in held:     # disable --all's list follows it, so enable --all brings the new name back
        ctx.files.write(ctx.paths.disabled_all_db, 0o600,
                        "".join(n + "\n" for n in dict.fromkeys(new if n == old else n for n in held)))
    if old in ctx.snap.resend:   # still to be re-sent under its new name: the device's copy is the old one
        ops.set_resend(ctx, [new], True)
    ops.rename_client(ctx, old, new_c)
    _after_rename(ctx, old, new_c, old_rules)


def _after_rename(ctx: Ctx, old: str, new_c: store.Client, old_rules: List[rules.RuleSpec]) -> None:
    """The entry already has its new name: everything that follows from that. Safe to repeat."""
    new = new_c.name
    conf, newconf = client_conf(ctx, old), client_conf(ctx, new)
    if ctx.snap.is_disabled(old):
        ops.set_disabled(ctx, old, False)
    ops.set_resend(ctx, [old], False)
    ops.write_wg_conf(ctx)
    # Moving between exits: the new exit's rules go in before the old ones come
    # out, so the client never falls back to the default exit in between; those
    # both have (main's, between a host config and a routes-only jump's) stay.
    new_rules = rules.client_rules(ctx.cfg, ctx.snap, new_c)
    if ops.wg_up(ctx) and old_rules != new_rules:
        ensure_jump_live(ctx, new_c)
        ctx.runner.sh_lines(rules.rule_cmds(new_rules, up=True))
        ctx.runner.sh_lines(rules.rule_cmds(old_rules, up=False, keep=new_rules))
    ctx.files.forget(conf)
    ctx.files.forget(ctx.paths.psk(old))
    ctx.out.info(f"config now: {newconf} (same keys: the device's tunnel keeps working; rename it there if you like)")


def _set_disabled(ctx: Ctx, words: List[str], disable: bool) -> None:
    """Disable (cut off now) or enable a client. Keys, config and address stay;
    only its peer leaves (or rejoins) wg0, live and in wg0.conf."""
    verb = "disable" if disable else "enable"
    name = get_name(ctx, words, verb)
    ops.lock_unless_asking(ctx)
    ops.require_server(ctx)
    c = existing(ctx, name)
    already = ctx.snap.is_disabled(name) == disable
    if already:
        ctx.out.info(f"'{name}' is already {verb}d")   # still applied below: an earlier one may have stopped
    elif disable:
        ctx.runner.step(f"Disable config '{name}' ({c.ip}): cut off now; keys, config and address kept",
                        f"wgt client enable {name}")
        ops.confirm(ctx, f"Disable {name}?")
    else:
        ctx.runner.step(f"Enable config '{name}' ({c.ip}) with its existing config", f"wgt client disable {name}")
    ops.lock_as_seen(ctx)
    if not already:
        ops.set_disabled(ctx, name, disable)
    if _apply_disabled(ctx, [c], disable):
        if disable:
            ctx.out.info(f"peer removed from {ctx.cfg.WG_IF} (other configs unaffected)")
        devices.apply_now(ctx)


def _apply_disabled(ctx: Ctx, entries: List[store.Client], disable: bool) -> bool:
    """wg0.conf, and the live wg0's peers, for <entries> just disabled (or enabled).
    False if wg0 is down: it applies when it starts."""
    ops.write_wg_conf(ctx)
    if not ops.wg_up(ctx):
        ctx.out.info(f"{ctx.cfg.WG_IF} is down; applies when it starts")
        return False
    for c in entries:
        if disable:
            ops.remove_live_peer(ctx, c.pub)
        else:
            ops.add_live_peer(ctx, c.name, c.pub, c.ip)
    return True


def _set_all_disabled(ctx: Ctx, words: List[str], disable: bool) -> None:
    """client disable --all: every config still enabled is cut off, and its name kept
    in clients.disabled-all (first, so a stop part-way can still be undone). enable
    --all: those, and only those, back in (one disabled on its own stays off); then
    the list goes. Keys, configs and addresses stay, as with one."""
    ops.no_more_words(words, f"wgt client {'disable' if disable else 'enable'} --all")
    ops.lock_unless_asking(ctx)
    ops.require_server(ctx)
    db = ctx.paths.disabled_all_db
    held = store.parse_disabled(ctx.files.read(db))
    if disable:
        names = [c.name for c in ctx.snap.clients if not ctx.snap.is_disabled(c.name)]
        if not names:
            ctx.out.info("every config is disabled already")
            return
        ctx.runner.step(f"Disable all {len(names)} enabled config(s): {' '.join(names)}; "
                        "keys, configs and addresses kept", "wgt client enable --all")
        ops.confirm(ctx, f"Disable all {len(names)} config(s)?")
        ops.lock_as_seen(ctx)
        ctx.files.write(db, 0o600, "".join(n + "\n" for n in dict.fromkeys(held + names)))
    else:
        names = [n for n in held if ctx.snap.client(n) is not None and ctx.snap.is_disabled(n)]
        if not held:
            ctx.out.info("nothing to enable: no 'wgt client disable --all' is in effect")
            return
        ctx.runner.step(f"Enable the {len(names)} config(s) 'disable --all' turned off: "
                        f"{' '.join(names) or '(none left)'}", "wgt client disable --all")
        ops.lock_as_seen(ctx)
    ops.set_disabled_many(ctx, names, disable)
    if _apply_disabled(ctx, [c for c in map(ctx.snap.client, names) if c is not None], disable):
        devices.apply_now(ctx)
        ctx.out.info(f"{len(names)} peer(s) {'removed from' if disable else 'back on'} {ctx.cfg.WG_IF}")
    if not disable:
        ctx.files.remove(db)


def cmd_disable(ctx: Ctx, words: List[str]) -> None:
    """wgt client disable [name] | --all"""
    if ctx.args.all:
        _set_all_disabled(ctx, words, True)
        return
    _set_disabled(ctx, words, True)


def cmd_enable(ctx: Ctx, words: List[str]) -> None:
    """wgt client enable [name] | --all"""
    if ctx.args.all:
        _set_all_disabled(ctx, words, False)
        return
    _set_disabled(ctx, words, False)


def cmd_show(ctx: Ctx, words: List[str]) -> None:
    """A client's config with keys redacted (--qr adds the QR code), and how to fetch it."""
    show(ctx, get_name(ctx, words, "show"), qr=bool(ctx.args.qr))


def show(ctx: Ctx, name: str, qr: bool) -> None:
    """Print <name>'s config (keys redacted), its QR code if <qr>, and how to fetch it."""
    conf = client_conf(ctx, name)
    text = store.read_text(conf)
    if text is None:
        raise WgtError(f"no config for '{name}' (see: wgt client list)")
    ctx.out.info(conf)
    ctx.out.line()
    sys.stdout.write(system.redact(text))
    if qr:
        ctx.out.line()
        show_qr(ctx, conf)
        handed_out(ctx, [name])
    ctx.out.line()
    fetch_hint(ctx, conf)


def handed_out(ctx: Ctx, names: List[str]) -> None:
    """<names> went to their devices (a QR code, a wormhole, wgt-ctl's copy): none of them is
    to be re-sent any more (clients.resend)."""
    due = [n for n in names if n in ctx.snap.resend]
    if not due:
        return
    if ctx.lock_fd is None:
        ops.take_lock(ctx)
    ops.set_resend(ctx, due, False)


def cmd_sent(ctx: Ctx, words: List[str]) -> None:
    """sent <config>...: these went to their devices some other way (wgt-ctl runs it for the
    copies it delivers): no longer listed as to be re-sent."""
    if not words:
        raise WgtError("usage: wgt client sent <config>...")
    for name in words:
        valid_name(name)
    handed_out(ctx, words)


def cmd_share(ctx: Ctx, words: List[str]) -> None:
    """Send a client's config with magic-wormhole (one-time code; 10 minutes)."""
    name = get_name(ctx, words, "share")
    conf = client_conf(ctx, name)
    if not os.path.isfile(conf):
        raise WgtError(f"no config for '{name}' (see: wgt client list)")
    if not shutil.which("wormhole"):
        raise WgtError("magic-wormhole not installed (apt-get install magic-wormhole)")
    if ctx.runner.dry_run:
        ctx.out.info(f"[dry-run] would run: wormhole send {conf}")
        return
    ctx.out.warn(f"this sends '{name}''s private key; give the code only to that person")
    ctx.out.info(f"receiver runs:  wormhole receive <code>   (then imports {os.path.basename(conf)} into WireGuard)")
    ctx.out.info("waiting up to 10 minutes; Ctrl-C cancels")
    # --foreground keeps wormhole in the terminal's process group, so Ctrl-C reaches it.
    rc, _ = ctx.runner.run(["timeout", "--foreground", "600", "wormhole", "send", "--code-length", "3", conf],
                           check=False)
    if rc != 0:
        raise WgtError("not received (cancelled or timed out); nothing was sent")
    handed_out(ctx, [name])


def cmd_list(ctx: Ctx, words: List[str]) -> None:
    """The clients table (or --tsv rows), then in a terminal the action menu.
    --watch: the table redrawn every 2s, the newest handshakes and traffic, until q.
    --alert: the same, and the terminal's bell when a config connects (a handshake
    within DEVICE_ACTIVE after none), with a line saying which."""
    ops.no_more_words(words, "wgt client list [--tsv|--watch|--alert]")
    if ctx.args.watch or ctx.args.alert:
        watch_clients(ctx, ctx.args.alert)
        return
    if ctx.args.tsv:
        for row in client_rows(ctx):
            ctx.out.line(row.tsv())
        return
    names = print_clients(ctx, numbered=True)
    if names and sys.stdout.isatty() and not ctx.args.yes and ui.have_tty():
        list_menu(ctx, names)


def active_configs(ctx: Ctx, now: float) -> Set[str]:
    """The configs in use: a handshake within DEVICE_ACTIVE, and not disabled."""
    hs = live.last_handshakes(ctx.runner, ctx.cfg.WG_IF, ctx.paths.handshake_db)
    return {c.name for c in ctx.snap.clients
            if not ctx.snap.is_disabled(c.name) and live.seen_within(hs, c.pub, DEVICE_ACTIVE, now)}


def watch_clients(ctx: Ctx, bell: bool) -> None:
    """client list --watch / --alert: the table, live."""
    if not logview.can_step():
        raise WgtError("--watch and --alert need a terminal (from wgt-ctl: one server, not all)")
    alerts = logview.Alerts()

    def table() -> str:
        ctx.reload()   # a config added or removed meanwhile shows up
        text = "\n".join(clients_table(ctx, numbered=False)[0])
        if not bell:
            return text
        new = alerts.update(active_configs(ctx, ctx.clock()), time.strftime("%H:%M:%S"))
        ring = "".join(logview.notice(f"{n} connected ({ctx.cfg.SERVER_NAME})") for n in new) + ("\a" if new else "")
        return text + "".join("\n  " + line for line in [""] + alerts.lines) + ring
    logview.watch(table, f"wgt client list on {ctx.cfg.SERVER_NAME}" + (", bell on" if bell else ""))


# The action menu after `client list`: (action, what it does). "toggle" shows
# as enable or disable, depending on the client.
ACTIONS = (
    ("show", "config, keys redacted"),
    ("qr", "config as a QR code"),
    ("share", "send with magic-wormhole"),
    ("rotate", "new keys; the current config stops working"),
    ("toggle", ""),
    ("rename", "new name, same keys"),
    ("remove", "delete the client, its keys and config"),
)


def list_menu(ctx: Ctx, names: List[str]) -> None:
    """After list: pick a client by number, then an action by number; runs one."""
    try:
        n = ui.pick_number("\n  Client # (Enter to exit): ", len(names))
    except ValueError as e:
        raise WgtError(f"no config number '{e}'") from None
    if n is None:
        return
    name = names[n - 1]
    disabled = ctx.snap.is_disabled(name)
    toggle = (("enable", "let back in with its existing config") if disabled
              else ("disable", "cut off now, keep keys and address"))
    items = [f"{label:<9} {what}" for label, what in
             (toggle if action == "toggle" else (action, what) for action, what in ACTIONS)]
    try:
        i = ui.menu(f"{name}:", items, "Action")
    except ValueError as e:
        raise WgtError(f"no action '{e}'") from None
    if i is None:
        return
    ctx.out.line()
    action = ACTIONS[i][0]
    if action in ("show", "qr"):
        show(ctx, name, qr=action == "qr")
    elif action == "share":
        cmd_share(ctx, [name])
    elif action == "rotate":
        cmd_rotate(ctx, [name])
    elif action == "toggle":
        _set_disabled(ctx, [name], not disabled)
    elif action == "rename":
        new = ui.ask("    New name: ")
        if new:
            cmd_rename(ctx, [name, new])
    elif action == "remove":
        cmd_remove(ctx, [name])


def cmd_client(ctx: Ctx, words: List[str]) -> Optional[int]:
    """wgt client <command>: dispatch; no command means list."""
    return ops.dispatch(ctx, "client", words, CLIENT_COMMANDS)


def cmd_device_rename(ctx: Ctx, words: List[str]) -> None:
    """Rename a device: every config of it (exits and WARP stay), and its static
    number with them. Keys and addresses don't change."""
    usage = "wgt device rename <device> <new-device>"
    if len(words) != 2:
        raise WgtError(f"usage: {usage}")
    old, new = words
    valid_name(old)
    new_name(ctx, new, renaming=old)
    if store.device_of(old) != old or store.device_of(new) != new:
        raise WgtError(f"a device name has no prefix (usage: {usage})")
    ops.take_lock(ctx)
    ops.require_server(ctx)
    configs = ctx.snap.device_clients(old)
    # --force finishes one that stopped half way: both names have configs, or only the new.
    if not configs and not (ctx.args.force and ctx.snap.device_clients(new)):
        # Every config moved but not the number yet looks just like this: say how to finish.
        hint = f"; if a rename to '{new}' stopped half way, finish it with --force" if ctx.snap.device_clients(new) \
            else " (see: wgt client list)"
        raise WgtError(f"no device '{old}'{hint}")
    if ctx.snap.device_clients(new) and not ctx.args.force:
        raise WgtError(f"a device '{new}' already exists (if a rename to it stopped half way, finish it with --force)")
    # --force can't tell a stopped rename from another device by its name alone. A stopped
    # one never left a config of <old> beside its new name (each moves in one write), and
    # <new> gets its number only in the last write, which takes <old>'s: while <old> still
    # has configs or a number, a numbered <new> is another device.
    targets = [store.config_name(*store.split_name(c.name)[:2], new) for c in configs]
    taken = [t for t in targets if ctx.snap.client(t)]
    numbered = ctx.snap.device_clients(new) and ctx.snap.device_number(new) is not None \
        and (configs or ctx.snap.device_number(old) is not None)
    if taken or numbered:
        why = f"configs {' '.join(taken)} already exist" if taken else "it has its own static address"
        raise WgtError(f"'{new}' is another device, not a rename that stopped half way ({why}): nothing renamed")
    # Checked first: a rename stopped half way couldn't be re-run ('<new>' would exist).
    missing = [c.name for c in configs if store.read_text(client_conf(ctx, c.name)) is None]
    if missing:
        raise WgtError(f"no config file for {' '.join(missing)}: nothing renamed")
    missing = [c.name for c in configs if not (store.read_text(ctx.paths.psk(c.name)) or "").strip()]
    if missing:
        raise WgtError(f"no preshared key for {' '.join(missing)}: nothing renamed (rotate them first)")
    for c in configs:
        code, warp, _ = store.split_name(c.name)
        rename_config(ctx, c.name, store.config_name(code, warp, new))
    for c in ctx.snap.device_clients(new) if ctx.args.force else []:   # ones the stopped run got to
        code, warp, _ = store.split_name(c.name)
        was = store.config_name(code, warp, old)
        if _left_behind(ctx, was):
            rename_config(ctx, was, c.name)
    if ctx.snap.device_number(old) is not None:
        ops.rename_device(ctx, old, new)


def cmd_device(ctx: Ctx, words: List[str]) -> Optional[int]:
    """wgt device <command>: dispatch; no command means list."""
    return ops.dispatch(ctx, "device", words,
                        {"list": devices.cmd_list, "set": devices.cmd_set, "rename": cmd_device_rename,
                         "group": devices.cmd_group, "ungroup": devices.cmd_ungroup})


CLIENT_COMMANDS = {
    "list": cmd_list, "add": cmd_add, "show": cmd_show, "share": cmd_share, "rotate": cmd_rotate,
    "rename": cmd_rename, "disable": cmd_disable, "enable": cmd_enable, "remove": cmd_remove,
    "sent": cmd_sent,
}
