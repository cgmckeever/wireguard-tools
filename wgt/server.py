"""The server's lifecycle: setup and rollback (setup's inverse, kept beside
it). Backup and restore are in backup.py.

Setup installs or updates everything: the WARP tunnel, then wg0. Whether a
config goes through WARP is in its name (warp.<device>), so there's no
server-wide switch: WARP failing leaves the plain configs working and blocks
the WARP ones (fail closed: never leaked) until it's fixed."""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import signal
from typing import TYPE_CHECKING, List, Optional, Tuple

from . import checks, clients, config, devices, exits, host, live, net, ops, render, rules, store, ui, units, warp
from .const import (
    ALL_WATCHDOGS,
    DEVICE_NETS,
    LEGACY_SETUP_DONE,
    MARKER,
    NO_NUMBER,
    OLD_NUMBER,
    ORIG_HOSTNAME,
    SERVER_FIRST,
    SERVER_GROUP,
    SERVER_LAST,
    SERVER_NUMBER_KEY,
    SET_HOSTNAME,
    SET_UP_KEYS,
    SETTING_KEYS,
    SETUP_DONE,
    TPK_NETS,
    WATCHDOGS,
)
from .errors import CommandFailed, Declined, WgtError
from .system import write_private

if TYPE_CHECKING:
    from .ctx import Ctx

HOSTNAME_CFG = "99-wg-tools-hostname.cfg"
PACKAGES = ("wireguard", "wireguard-tools", "iptables", "curl", "ca-certificates", "iputils-ping",
            "qrencode", "magic-wormhole", "logrotate")


# --- small pieces ---

def run_down_hooks(ctx: Ctx) -> None:
    """Run wg0's PostDown lines directly (rollback, error cleanup)."""
    ctx.runner.sh_lines(rules.hook_cmds(ctx.cfg, ctx.snap, ctx.pub_if, up=False))


def install_packages(ctx: Ctx) -> None:
    """apt-get install whichever of PACKAGES are missing."""
    missing = [p for p in PACKAGES
               if ctx.runner.query(["dpkg-query", "-W", "-f=${Status}", p]).strip() != "install ok installed"]
    if not missing:
        ctx.out.info("packages present")
        return
    ctx.runner.step(f"Install packages: {' '.join(missing)}", f"apt-get remove {' '.join(missing)}")
    # A fresh VPS's unattended-upgrades often holds dpkg's lock for a while: wait for it.
    wait = ["-o", "DPkg::Lock::Timeout=300"]
    ctx.runner.run(["apt-get"] + wait + ["update"])
    ctx.runner.run(["env", "DEBIAN_FRONTEND=noninteractive", "apt-get"] + wait + ["install", "-y",
                    "--no-install-recommends"] + missing)


def guard_default_route(ctx: Ctx) -> None:
    """Abort (and stop warp) if the default route went into one of wgt's own interfaces
    (WARP, wg0, a jump): SSH depends on the real one. A default route that moved to
    another real gateway (the provider's DHCP, a network change) is recorded instead:
    nothing in wgt could ever record it again, and every setup would stop here."""
    if ctx.runner.dry_run:
        return
    rec = store.state_get(ctx.snap.state, "DEFAULT_ROUTE")
    now = host.default_route(ctx.runner)
    if host.route_key(now) == host.route_key(rec):
        return
    # Recorded only when it's the same public interface with a new gateway: another
    # interface (a third party's tun0, a renamed NIC) would leave NAT on the old one.
    dev = host.route_dev(now) if now else ""
    if not now or dev != host.route_dev(rec or ""):
        ctx.out.warn(f"default route changed (was: {rec}, now: {now or 'none'})")
        ctx.runner.run(["systemctl", "stop", f"wg-quick@{ctx.cfg.WARP_IF}"], check=False)
        raise WgtError("default route changed; investigate before re-running")
    ctx.out.warn(f"the default route moved to another gateway (was: {rec}, now: {now}): recorded")
    ops.state_set(ctx, "DEFAULT_ROUTE", now)


def link_wgt(ctx: Ctx) -> None:
    """/usr/local/sbin/wgt -> this checkout's bin/wgt, so it runs from anywhere."""
    link = ctx.paths.wgt_link
    target = units.checkout_wgt()
    if os.path.islink(link) and os.readlink(link) == target:
        return
    ctx.runner.step(f"Link {link} -> {target}", f"rm {link}")
    ctx.runner.run(["ln", "-sfn", target, link])


# --- WARP ---

def provision_warp(ctx: Ctx) -> bool:
    """Install, register and bring up the WARP tunnel, then test it. False if
    WARP isn't usable (nothing on the client side depends on it yet)."""
    ctx.out.log("WARP tunnel")
    if not warp.install_wgcf(ctx, reinstall=ctx.args.force) or not warp.register(ctx, regenerate=ctx.args.force):
        return False
    profile = ctx.paths.wgcf_profile()
    changed = agreed = False
    if not os.path.isfile(profile):
        if not ctx.runner.dry_run:
            raise WgtError(f"missing {profile}")
        ctx.out.info(f"[dry-run] would write {ctx.cfg.warp_conf} from {profile} "
                     f"(Table = off, MTU {ctx.cfg.WARP_MTU}, no DNS)")
    else:
        ops.ensure_managed(ctx, ctx.cfg.warp_conf)
        text = warp.render_profile(ctx, profile)
        if units.restart_due(ctx, ctx.cfg.WARP_IF, ctx.cfg.warp_conf, text):
            units.agree_restart(ctx, ctx.cfg.WARP_IF)   # before the write: a no leaves warp.conf as warp runs it
            agreed = True
        changed = ctx.files.write_config(ctx.cfg.warp_conf, 0o600, text)
    try:
        units.start_unit(ctx, ctx.cfg.WARP_IF, changed, agreed=agreed)
    except CommandFailed as e:
        ctx.out.warn(f"WARP won't start: {e}")
        return False
    guard_default_route(ctx)
    if ctx.runner.dry_run:
        ctx.out.log("Dry run: skipping WARP tests")
        return True
    ctx.out.log("WARP tests")
    res = checks.Tests(ctx).run("warp")
    if res.failed:
        ctx.out.warn(f"WARP failed {res.failed} check(s); see 'wgt status'")
        return False
    ctx.out.info(f"WARP is working ({res.passed} checks passed)")
    return True


# --- setup's questions and review ---

def ask_subnet(ctx: Ctx) -> bool:
    """First setup without --subnet: ask for the client subnet, Enter keeps the
    random default. --yes, --dry-run and no terminal take the default. True if
    something was typed."""
    if not ctx.cfg.subnet_defaulted or ctx.runner.dry_run or ctx.args.yes or not ui.have_tty():
        return False
    default = ctx.cfg.WG_SUBNET
    while True:
        reply = ui.ask(f"    Client subnet [{default}]: ")
        trial = copy.deepcopy(ctx.cfg)
        trial.values["WG_SUBNET"] = reply or default
        try:
            trial.finalize(ctx.facts.kernel_ipv6)
        except WgtError as e:
            ctx.out.info(str(e))
            continue
        ctx.cfg.values["WG_SUBNET"] = reply or default
        ctx.cfg.finalize(ctx.facts.kernel_ipv6)
        return bool(reply)


def settle_number(ctx: Ctx) -> None:
    """This run's server number (ctx.cfg.number_word), before the review shows it: kept once
    the server has one (only `wgt number` changes it); --server-number gives one; a first
    setup on a terminal asks, suggesting the last (wgt alone counts down, as for devices:
    wgt-ctl counts up from the first and passes its own). Without one, nothing static runs."""
    have, asked = ctx.cfg.number_word, ctx.args.server_number
    if asked and not config.valid_server_number(asked):
        raise WgtError(f"--server-number is {SERVER_FIRST}-{SERVER_LAST}: '{asked}'")
    if asked and asked != have and have not in (NO_NUMBER, OLD_NUMBER) and not ctx.args.renumber:
        raise WgtError(f"this server is number {have}, which setup never changes: wgt number {asked}")
    if asked:
        ctx.cfg.number_word = asked
        return
    fresh = not ctx.cfg.saved.get("WG_SUBNET")
    if have != NO_NUMBER or not fresh or ctx.runner.dry_run or ctx.args.yes or not ui.have_tty():
        return
    while True:
        reply = ui.ask(f"    Server number, for its device network 10.9.<number>.0/24 ({SERVER_FIRST}-{SERVER_LAST}; "
                       f"each of your servers its own; 'none' for no static addresses) [{SERVER_LAST}]: ")
        if reply == NO_NUMBER:
            return
        word = reply or str(SERVER_LAST)
        if config.valid_server_number(word):
            ctx.cfg.number_word = word
            return
        ctx.out.info(f"a server number is {SERVER_FIRST}-{SERVER_LAST}, or none")


def ensure_subnet6(ctx: Ctx) -> None:
    """Pick the client IPv6 /64 once (saved with the rest)."""
    if not ctx.cfg.values.get("WG_SUBNET6"):
        ctx.cfg.values["WG_SUBNET6"] = net.random_subnet6()
        ctx.cfg.finalize(ctx.facts.kernel_ipv6)


def review_settings(ctx: Ctx, subnet_asked: bool) -> None:
    """Before anything changes: the settings this run uses, where each comes
    from and what differs from the last setup; then ask to continue (even with
    --yes, unless there's no terminal; --dry-run doesn't ask)."""
    fresh = not ctx.cfg.saved.get("WG_SUBNET")
    if not ctx.cfg.values.get("ENDPOINT"):
        detected = live.trace_field(live.trace(ctx.runner, "-4"), "ip")
        if detected:   # what's confirmed below is what save_config saves, not a second lookup
            ctx.cfg.values["ENDPOINT"], ctx.cfg.sources["ENDPOINT"] = detected, "detected"
    ctx.out.log("Settings (first setup)" if fresh else f"Settings (re-run; saved in {ctx.paths.state})")
    rep = checks.settings_table(ctx, running=False, subnet_asked=subnet_asked)
    for line in rep.lines:
        ctx.out.line(line)
    if fresh:
        ctx.out.info("Nothing is set up yet; these are saved for re-runs and wgt client.")
    elif not rep.changes:
        ctx.out.info("No changes to settings since the last setup.")
    else:
        ctx.out.info("Changes since the last setup:")
        for c in rep.changes:
            ctx.out.info(f"  {c}")
        if rep.changes_client_configs and ctx.snap.clients:
            ctx.out.info("Client configs will be rewritten; re-send them.")
    own_dns = dns_on_server(ctx)
    if own_dns:
        ctx.out.warn(f"DNS {', '.join(own_dns)} is this server's tunnel address, which only devices in the "
                     f"'{SERVER_GROUP}' group can reach: the others get no DNS (wgt device group <device> "
                     f"{SERVER_GROUP}, or another --dns)")
    ctx.runner.current_step = "review settings"
    if ctx.runner.dry_run:
        return
    if not ui.have_tty():
        if not ctx.args.yes:
            raise WgtError("no terminal to confirm the settings; re-run with --yes")
        return
    if not ui.yes("Continue?", default=True):
        raise WgtError("aborted at: review settings (nothing changed)")


def dns_on_server(ctx: Ctx) -> List[str]:
    """The WG_DNS entries that are this server's own tunnel addresses (WGT-SERVER
    guards them: devices outside the server group are refused there)."""
    own = {ipaddress.ip_address(a) for a in (ctx.cfg.server_ip, ctx.cfg.device_server_ip) if a}
    if ctx.cfg.ipv6:
        own.add(ipaddress.ip_address(f"{ctx.cfg.p6}::1"))
    found = []
    for entry in (d.strip() for d in ctx.cfg.WG_DNS.split(",")):
        try:
            if ipaddress.ip_address(entry) in own:
                found.append(entry)
        except ValueError:
            continue   # a search domain
    return found


def offer_hostname(ctx: Ctx) -> None:
    """Offer to rename the host to the server name when they differ (terminal
    only). /etc/hosts is updated and cloud-init kept from restoring the old name."""
    full = ctx.facts.hostname
    cur = host.short_name(full)
    want = ctx.cfg.SERVER_NAME.lower()
    if cur.lower() in (want, "localhost") or not re.match(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", want):
        return
    if ctx.runner.dry_run or ctx.args.yes or not ui.have_tty():
        return
    if not ui.yes(f"Update hostname {cur} to {want}?", default=True):
        return
    new = want + (full[len(cur):] if "." in full else "")   # keep the domain part
    ctx.runner.step(f"Rename host {full} -> {new} (and in {ctx.paths.hosts_file})", "wgt rollback")
    # Recorded first, so rollback can put the name back after a stop anywhere below. The
    # first original stays while the host has the name setup gave it (a second rename's
    # "old" name is setup's own); renamed by hand since, that name is the one to go back to.
    if not store.state_get(ctx.snap.state, ORIG_HOSTNAME) or full != store.state_get(ctx.snap.state, SET_HOSTNAME):
        ops.state_set(ctx, ORIG_HOSTNAME, full)
    ops.state_set(ctx, SET_HOSTNAME, new)
    ctx.runner.run(["hostnamectl", "set-hostname", new])
    hosts = store.read_text(ctx.paths.hosts_file) or ""
    word = rf"(?<![\w.-]){re.escape(cur)}(?![\w-])"   # not inside ip6-localhost, or a longer name
    if re.search(word, hosts):
        ctx.files.write(ctx.paths.hosts_file, 0o644, re.sub(word, want, hosts))
    if os.path.isdir(ctx.paths.cloud_cfg_dir):
        ctx.files.write(os.path.join(ctx.paths.cloud_cfg_dir, HOSTNAME_CFG), 0o644,
                        "preserve_hostname: true\n")


def renumbering(ctx: Ctx) -> bool:
    """A new --subnet with clients present: renumber_clients will move them."""
    old = ctx.cfg.saved.get("WG_SUBNET", "")
    return bool(old) and old != ctx.cfg.WG_SUBNET and bool(ctx.snap.clients)


def renumber_clients(ctx: Ctx) -> None:
    """A new --subnet with clients present: move each client to the same host
    number in the new subnet (keys unchanged) and rewrite allowed-IPs entries
    naming the old subnet. Their configs are updated afterwards; re-send them."""
    if not renumbering(ctx):
        return
    old = ctx.cfg.saved["WG_SUBNET"]
    old_int = net.network_int(old)
    in_old = range(old_int, old_int + (1 << (32 - int(old.split("/")[1]))))
    in_new = range(ctx.cfg.first_host, ctx.cfg.last_host + 1)
    moves, entries = [], []
    for c in ctx.snap.clients:
        ip = net.ip2int(c.ip)
        n = ctx.cfg.net_int + ip - old_int
        if ip in in_new and (ip not in in_old or n not in in_new):
            # Already in the new subnet. Outside the old one, an earlier run moved it, then
            # stopped before saving the subnet (clients.db moves in one write, and a client
            # still to move is in the old one): shifted again it could land inside the new one
            # once more. Inside both and shifted out of the new one: that earlier run, or a
            # shrink into part of the old subnet left it there unmoved. Either way it keeps
            # its address (two the same: below).
            n = ip
        if n not in in_new:
            raise WgtError(f"config '{c.name}' ({c.ip}) has no matching address in {ctx.cfg.WG_SUBNET}; "
                           f"use a subnet at least as large as {old}")
        new_ip = net.int2ip(n)
        allowed = ",".join(ctx.cfg.WG_SUBNET if a == old else a for a in c.allowed.split(",")) if c.allowed else ""
        if new_ip != c.ip:
            moves.append(f"{c.name} {c.ip} -> {new_ip}")
        entries.append(store.Client(c.name, new_ip, c.pub, allowed))
    clash = sorted({e.ip for e in entries if sum(x.ip == e.ip for x in entries) > 1})
    if clash:
        raise WgtError(f"moving the configs to {ctx.cfg.WG_SUBNET} would give two of them {', '.join(clash)}; "
                       f"use a subnet at least as large as {old}")
    if moves:
        ctx.runner.step(f"Move {len(moves)} client(s) from {old} to {ctx.cfg.WG_SUBNET} (same host numbers and "
                        "keys; their configs change, re-send them)", f"wgt setup --subnet {old}")
        for m in moves:
            ctx.out.info(m)
        ops.confirm(ctx, f"Move the configs to {ctx.cfg.WG_SUBNET}?")
    ops.replace_clients(ctx, entries)


def save_config(ctx: Ctx) -> None:
    """Persist the settings for later runs, ENDPOINT as ops.resolve_endpoint left it.
    One place, after the last question: a no leaves every saved setting as wg0 runs it.
    The server's number too: always written, so a server set up before numbers is told
    from one with none (and its backups from those made before them)."""
    if store.state_get(ctx.snap.state, SERVER_NUMBER_KEY) != ctx.cfg.number_word:
        ops.state_set(ctx, SERVER_NUMBER_KEY, ctx.cfg.number_word)
    for k in SETTING_KEYS:
        if store.state_get(ctx.snap.state, k) != ctx.cfg.values[k]:
            ops.state_set(ctx, k, ctx.cfg.values[k])


def record_baseline(ctx: Ctx) -> None:
    """Record the pre-install default route, public interface and forwarding once."""
    route = ctx.facts.default_route
    if not route:
        raise WgtError("no IPv4 default route; refusing to continue")
    if host.route_dev(route) == ctx.cfg.WARP_IF:
        raise WgtError(f"default route already points at {ctx.cfg.WARP_IF}; fix routing first")
    if not store.state_get(ctx.snap.state, "DEFAULT_ROUTE"):
        # DEFAULT_ROUTE last: it marks the baseline recorded, so a stop before it records
        # all of it again (forwarding isn't changed until later) rather than none of the rest.
        ops.state_set(ctx, "ORIG_IP_FORWARD", live.sysctl(ctx.runner, "net.ipv4.ip_forward"))
        if ctx.facts.kernel_ipv6:
            ops.state_set(ctx, "ORIG_IP6_FORWARD", live.sysctl(ctx.runner, "net.ipv6.conf.all.forwarding"))
        ops.state_set(ctx, "PUB_IF", host.route_dev(route))
        ops.state_set(ctx, "DEFAULT_ROUTE", route)
    ctx.out.info(f"default route: {route} (public interface {host.route_dev(route)})")


def _have_server_key(ctx: Ctx) -> bool:
    return store.is_nonempty(ctx.paths.server_key)


def _public_key(ctx: Ctx, key: str) -> str:
    """The public half of a private key (given on stdin, never on the command line)."""
    pub = ctx.runner.query(["wg", "pubkey"], input=key + "\n").strip() if key else ""
    if not pub:
        raise WgtError("could not generate the server keys")
    return pub


def server_keys_due(ctx: Ctx) -> bool:
    """New server keys are to be made: there are none, or --new-server-keys
    regenerates them (asked: every client then has to be rotated). Nothing is
    written here, but a server.pub that is missing or isn't the key's (a run stopped
    between writing the two): it follows from server.key, which wg0 loads. The
    keys themselves: write_server_keys does that once a restart of a running wg0 is
    agreed (restart_needed), so a no keeps the key wg0 runs."""
    p = ctx.paths
    if _have_server_key(ctx) and not ctx.args.new_server_keys:
        pub = _public_key(ctx, (store.read_text(p.server_key) or "").strip())
        had = (store.read_text(p.server_pub) or "").strip()
        if had != pub:
            ctx.runner.step(f"Write {p.server_pub} from {p.server_key} ("
                            + ("it was missing)" if not had else "it held another key's public half)"),
                            f"rm {p.server_pub}" if not had else "none (configs need the key's own)")
            if not ctx.runner.dry_run:
                write_private(p.server_pub, pub + "\n")
        ctx.out.info("server keys present")
        return False
    if _have_server_key(ctx):
        ctx.runner.step("Regenerate server keys (--new-server-keys): every config must be re-issued "
                        "(wgt client rotate)",
                        f"restore {p.server_key} and {os.path.basename(p.server_pub)} from their copies in "
                        f"{ctx.files.change_dir(p.server_key)}")
        ops.confirm(ctx, "Regenerate the server keys? Every config stops working until rotated")
    else:
        ctx.runner.step(f"Generate server keypair ({p.server_key})", f"rm {p.server_key} {p.server_pub}")
    return True


def write_server_keys(ctx: Ctx) -> None:
    """The new server keypair server_keys_due announced; old keys stay recoverable
    (change copies) until --purge."""
    p = ctx.paths
    if _have_server_key(ctx):
        ctx.files.backup(p.server_key)
        ctx.files.backup(p.server_pub)
    if ctx.runner.dry_run:
        return
    key = ctx.runner.query(["wg", "genkey"]).strip()
    pub = _public_key(ctx, key)
    write_private(p.server_key, key + "\n")
    write_private(p.server_pub, pub + "\n")


def sync_client_configs(ctx: Ctx, old_name: str) -> None:
    """Keep every client config named <server>.<client>.conf (renaming ones
    still under the server's previous name), pointed at the current
    endpoint, port, DNS and MTU, with its current addresses and allowed IPs,
    and the server's device network. Keys are unchanged, so only the configs
    need re-sending. One whose device network changed is recorded until it's
    handed out again (clients.resend: wgt test lists them), since a device's
    copy, swept into a warped carrier, routes the old one."""
    endpoint = f"{ctx.cfg.values['ENDPOINT']}:{ctx.cfg.WG_PORT}"
    stale: List[str] = []
    renetted: List[str] = []
    writes: List[Tuple[str, str]] = []
    for c in ctx.snap.clients:
        conf = clients.client_conf(ctx, c.name)
        # Before the move: once moved (not in a dry run) src is conf, and a renamed one must still be listed.
        moved = not os.path.isfile(conf)
        src = conf if not moved else _move_to_current_name(ctx, c.name, conf, old_name)
        if not src:
            continue
        text = store.read_text(src) or ""
        new = render.with_client_settings(ctx.cfg, text, c.ip, c.allowed, endpoint)
        changed = new != text   # a setting a device uses: re-send
        if render.device_network_of(text) != ctx.cfg.device_net:
            changed = True
            renetted.append(c.name)
        # A comment only: the header follows a --name change (wgt-ctl reads the server from it).
        new = render.with_device_network(render.with_client_header(ctx.cfg, new, c.name), ctx.cfg.device_net)
        if new != text:
            writes.append((conf, new))
        if (changed or moved) and c.name not in stale:
            stale.append(c.name)
    # Recorded before the headers change: after, a re-run would find them current and never know.
    ops.set_resend(ctx, renetted, True)
    for conf, new in writes:
        ctx.files.write(conf, 0o600, new)
    if stale:
        ctx.out.warn(f"configs changed (now {ctx.cfg.SERVER_NAME}.<config>.conf at {endpoint}); re-send them "
                     f"(wgt client share/show --qr): {' '.join(stale)}")


def _move_to_current_name(ctx: Ctx, name: str, conf: str, old_name: str) -> str:
    """A client config still under the server's previous name (setup --name), or any
    earlier one: move it to <conf>. Returns where its text is now ("" if there is none; in
    a dry run it is still at the old name)."""
    src = ctx.paths.client_conf(old_name, name) if old_name else ""
    if not src or not os.path.isfile(src):
        # A setup --name that stopped after saving the new name left the rest under the
        # name before it, which <old_name> (the saved one) no longer is: any other server's.
        src = next((p for p in clients.removal_targets(name, ctx.paths.client_dir)
                    if p.endswith(f".{name}.conf") and p != conf), "")
    if not src:
        return ""
    ctx.runner.step(f"Rename {src} to {os.path.basename(conf)}", f"mv {conf} {src}")
    if ctx.runner.dry_run:
        return src
    os.replace(src, conf)
    return conf


def sysctl_wanted(ctx: Ctx) -> Tuple[List[str], Optional[str]]:
    """The forwarding sysctls this server should have, and its accept_ra now."""
    accept_ra = live.sysctl(ctx.runner, render.accept_ra_key(ctx.pub_if)) or None
    return render.sysctl_lines(ctx.cfg, ctx.pub_if, ctx.facts.has_ipv6, accept_ra), accept_ra


def write_history_rotation(ctx: Ctx) -> None:
    """logrotate's rule for the history file, keeping HISTORY_MONTHS of it."""
    path = ctx.paths.logrotate_file
    text = render.render_logrotate(ctx.paths.history_file, ctx.cfg.HISTORY_MONTHS)
    if store.read_text(path) != text:
        ctx.runner.step(f"Keep the history ({ctx.paths.history_file}) {ctx.cfg.HISTORY_MONTHS} months: {path}",
                        "wgt rollback")
    ctx.files.write(path, 0o644, text)


def write_sysctl(ctx: Ctx) -> None:
    """Persist and apply the forwarding sysctls."""
    lines, accept_ra = sysctl_wanted(ctx)
    # Remember accept_ra before we change it, so rollback can restore it.
    if any("accept_ra" in line for line in lines) and not store.state_get(ctx.snap.state, "ORIG_ACCEPT_RA"):
        ops.state_set(ctx, "ORIG_ACCEPT_RA", accept_ra or "")
    current = store.read_text(ctx.paths.sysctl_file)
    # Compared as sets: an existing file in the older order (forwarding before accept_ra)
    # is rewritten quietly, without a step or a question.
    if current is None or sorted(line for line in current.splitlines() if not line.startswith("#")) != sorted(lines):
        orig = store.state_get(ctx.snap.state, "ORIG_IP_FORWARD") or live.sysctl(ctx.runner, "net.ipv4.ip_forward")
        ctx.runner.step(f"Enable forwarding ({ctx.paths.sysctl_file}: {'; '.join(lines)})",
                        f"wgt rollback (restores ip_forward={orig})")
        ops.confirm(ctx, "Enable forwarding?", default_yes=True)   # clients get nowhere without it
    ctx.files.write(ctx.paths.sysctl_file, 0o644, render.render_sysctl(lines))
    for line in lines:
        k, v = (x.strip() for x in line.split("="))
        if live.sysctl(ctx.runner, k) != v:
            ctx.runner.run(["sysctl", "-q", "-w", f"{k}={v}"])


def write_dropin(ctx: Ctx) -> None:
    """Start wg0 after warp at boot (Wants, not Requires: plain configs must work
    even if warp can't come up; RT_TABLE's blackhole stops the warp.* ones)."""
    if ctx.files.write(ctx.cfg.dropin, 0o644, render.render_dropin(ctx.cfg)):
        ctx.runner.run(["systemctl", "daemon-reload"])


NETWORKD_CONF = """# Managed by wireguard-tools: wgt rollback removes it.
# systemd-networkd, when it (re)starts (an upgrade can restart it), removes routing
# rules and routes it didn't make: wg0's, which send warp.* and jump configs their
# way and blackhole them when it's down. Without them those configs leave straight out.
[Network]
ManageForeignRoutingPolicyRules=no
ManageForeignRoutes=no
"""


def write_networkd_conf(ctx: Ctx) -> None:
    """Keep systemd-networkd off wg0's rules and routes (NETWORKD_CONF). Read when networkd
    starts, so nothing restarts it here: that restart is what this guards against. It runs
    as systemd-network, not root: its folder must be 0755 (made under wgt's umask 077 it
    would be 0700, and networkd would silently skip the file)."""
    folder = os.path.dirname(ctx.paths.networkd_file)
    if not ctx.runner.dry_run:
        os.makedirs(folder, exist_ok=True)
        os.chmod(folder, 0o755)
    ctx.files.write(ctx.paths.networkd_file, 0o644, NETWORKD_CONF)


def save_location(ctx: Ctx) -> None:
    """Where this server is, for people (`host:Atlanta` in client lists):
    --location, else looked up once from the public IP (ipinfo.io city),
    saved as LOCATION in wg-tools.state."""
    want = ctx.args.location
    if not want and store.state_get(ctx.snap.state, "LOCATION"):
        return
    if not want:
        out = ctx.runner.query(["curl", "-fsS", "--max-time", "8", "https://ipinfo.io/json"])
        try:
            found = json.loads(out or "{}")
        except ValueError:
            found = {}
        # Not a traceback for an answer that isn't an object, nor "None" for a null city.
        city = found.get("city") if isinstance(found, dict) else None
        want = store.one_line(city) if isinstance(city, str) else ""
        if not want:
            ctx.out.info("location: not found (set one: wgt setup --location \"Atlanta, GA\")")
            return
    if want != store.state_get(ctx.snap.state, "LOCATION"):
        ops.state_set(ctx, "LOCATION", want)
        ctx.out.info(f"location: {want}")


def restart_if_drifted(ctx: Ctx) -> None:
    """wg0.conf is unchanged, but the running rules may not be its rules (wg0
    last started with an older config): restart wg0 so its PostUp applies them."""
    drift = checks.Tests(ctx).wg0_drift()
    if not drift:
        return
    unit = f"wg-quick@{ctx.cfg.WG_IF}"
    ctx.runner.step(f"Restart {ctx.cfg.WG_IF}: its running rules don't match {ctx.cfg.wg_conf} "
                    f"({ui.first_few(drift, ', ')})",
                    f"systemctl restart {unit}")
    ops.confirm(ctx, f"Restart {ctx.cfg.WG_IF} now?")
    ctx.runner.run(["systemctl", "restart", unit])


def refuse_interface_change(ctx: Ctx) -> None:
    """A new interface name would start beside the running one, not replace it."""
    for key, flag in (("WG_IF", "--wg-if"), ("WARP_IF", "--warp-if")):
        was = ctx.cfg.saved.get(key, "")
        if was and was != ctx.cfg.values[key] and live.if_exists(ctx.runner, was):
            raise WgtError(f"{was} is running; {flag} can't rename it. wgt rollback first, then setup {flag}")


def refuse_routed_subnet(ctx: Ctx) -> None:
    """A subnet the host already routes could cut off the way to it (SSH included).
    The servers' device networks too, all of them (a number can change): wg0 takes its
    own one's first address whatever the subnet."""
    own_if = ctx.cfg.saved.get("WG_IF") or ctx.cfg.WG_IF
    # Up or not: a wg0 started before static addresses existed doesn't hold it yet, and
    # its own routes (once it does) are left out by routed_overlap.
    clash = net.routed_overlap(DEVICE_NETS, ctx.facts.routes4, own_if)
    if clash:
        raise WgtError(f"this host already routes {clash}, which overlaps {DEVICE_NETS}, the servers' device "
                       f"networks (static addresses; {ctx.cfg.WG_IF} takes one): free it first")
    subnet = ctx.cfg.WG_SUBNET
    for reserved in TPK_NETS:
        if ipaddress.ip_network(subnet, strict=False).overlaps(ipaddress.ip_network(reserved)):
            raise WgtError(f"subnet {subnet} overlaps {reserved}, which tunnel-puck uses on a gateway "
                           "(NETWORKS.md): pick another")
    if subnet == ctx.cfg.saved.get("WG_SUBNET") and ops.wg_up(ctx):
        return   # it's wg0's own route (a restored subnet is still new to this host)
    clash = net.routed_overlap(subnet, ctx.facts.routes4, own_if)
    if clash:
        raise WgtError(f"subnet {subnet} overlaps {clash}, which this host already routes; pick another")
    for code, routes in ctx.snap.routes.items():
        why = exits.route_clash(subnet, routes)
        if why:
            raise WgtError(f"jump {code}'s routes: {why} (wgt jump routes {code} ...); pick another subnet")


def refuse_busy_port(ctx: Ctx) -> None:
    """A UDP port something else here holds (another WireGuard interface, a tunnel-puck
    link, a program): wg0 couldn't start on it ("Address already in use"), after setup
    had stopped it. Found on bossk, whose puck link has 51821. wg0's own port is fine."""
    port, r = ctx.cfg.WG_PORT, ctx.runner
    if live.if_exists(r, ctx.cfg.WG_IF) and live.listen_port(r, ctx.cfg.WG_IF) == port:
        return
    if not r.query(["ss", "-Hlun", f"sport = :{port}"]).strip():
        return
    others = [f.split()[0] for f in r.query(["wg", "show", "all", "listen-port"]).splitlines()
              if len(f.split()) == 2 and f.split()[1] == port and f.split()[0] != ctx.cfg.WG_IF]
    held = f"WireGuard interface {', '.join(others)}" if others else f"another program (ss -lunp 'sport = :{port}')"
    raise WgtError(f"udp/{port} is already in use here, by {held}: pick another port (--port)")


def restart_needed(ctx: Ctx, keys_changed: bool = False) -> bool:
    """wg0 is running and its settings are about to change. Asks first: nothing
    can be asked once it's down. Asked before the settings are saved and the
    client configs rewritten, so a no leaves both as wg0 runs them. A subnet
    move (renumbering, not yet done) always changes wg0's Address, and new server
    keys (<keys_changed>) its key, which wg0.conf only names by path."""
    current = ctx.files.read(ctx.cfg.wg_conf)
    if not ops.wg_up(ctx) or current is None:
        return False   # down or new: nothing to restart
    if not renumbering(ctx) and not keys_changed \
            and store.entries(current) == store.entries(ops.render_wg_conf(ctx)):
        return False   # only comments differ
    units.agree_restart(ctx, ctx.cfg.WG_IF,
                        f"Restart {ctx.cfg.WG_IF} for its new config (clients reconnect in a few seconds)")
    return True


def stop_before_rewrite(ctx: Ctx) -> None:
    """Stop wg0 with its current config, so its PostDown removes exactly the rules
    its PostUp added (old subnet, old port)."""
    unit = f"wg-quick@{ctx.cfg.WG_IF}"
    if live.unit_active(ctx.runner, unit):
        ctx.runner.run(["systemctl", "stop", unit])
    else:
        ctx.runner.run(["wg-quick", "down", ctx.cfg.WG_IF])


# --- commands ---

def cmd_setup(ctx: Ctx, words: List[str]) -> None:
    """wgt setup: install or update everything; safe to re-run, and a change
    of settings is shown and confirmed first."""
    ops.no_more_words(words, "wgt setup [--name N] [--subnet ...] (settings are flags)")
    old_name = ctx.cfg.saved.get("SERVER_NAME", "")
    asked = ask_subnet(ctx)
    settle_number(ctx)
    ensure_subnet6(ctx)
    review_settings(ctx, asked)
    # Not before the review: the watchdogs skip every run while the lock is held, and its
    # Continue? may wait (a device switching to an idle jump would stay blocked). It changes
    # nothing, and take_lock refuses if another setup changed the settings it showed.
    ops.take_lock(ctx)
    # Confirmed, so finish whatever happens to the terminal: the session may be running
    # through wg0, and dying between its stop and its start would leave it down.
    with ops.ignoring(signal.SIGHUP):
        _apply_setup(ctx, old_name)


def _apply_setup(ctx: Ctx, old_name: str) -> None:
    """Everything after the settings are confirmed."""
    # Refuse to take over a wg0.conf we didn't create, before saving or touching anything.
    ops.ensure_managed(ctx, ctx.cfg.wg_conf)
    refuse_interface_change(ctx)
    refuse_routed_subnet(ctx)
    refuse_busy_port(ctx)
    offer_hostname(ctx)
    record_baseline(ctx)
    install_packages(ctx)
    link_wgt(ctx)
    if not provision_warp(ctx):
        ctx.out.warn("WARP isn't working: warp.* configs are blocked until it is (plain configs work); "
                     "see 'wgt status', then re-run setup")
    ctx.out.log("WireGuard server (configs named warp.* leave through WARP, the rest straight out)")
    keys_changed = server_keys_due(ctx)
    ops.resolve_endpoint(ctx)   # saved by save_config, with the rest
    save_location(ctx)
    write_sysctl(ctx)
    write_history_rotation(ctx)
    write_dropin(ctx)
    write_networkd_conf(ctx)
    # Late: until here a failure (WARP, a checksum) leaves the running wg0 and the
    # databases agreeing about the subnet and settings. The restart is asked first,
    # then a subnet move: a no to either stops before the settings, the server keys
    # and the configs devices get change.
    was_up = ops.wg_up(ctx)
    restarting = restart_needed(ctx, keys_changed)
    renumber_clients(ctx)
    if keys_changed:
        write_server_keys(ctx)
    units.remember_opened_ports(ctx)   # before save_config replaces the saved WG_PORT
    save_config(ctx)
    sync_client_configs(ctx, old_name)
    changed = keys_changed
    # From the stop until wg0 is back, nothing may end this: it would stay down.
    with ops.ignoring(*((signal.SIGINT, signal.SIGTERM) if restarting and not ctx.runner.dry_run else ())):
        try:
            if restarting:
                stop_before_rewrite(ctx)
            changed = ops.write_wg_conf(ctx) or keys_changed
            units.open_firewall(ctx, rules.out_ifs(ctx.cfg, ctx.pub_if, ctx.snap.exits), move_port=True)
        finally:
            if restarting and ctx.runner.dry_run:
                ctx.out.info(f"[dry-run] would then start wg-quick@{ctx.cfg.WG_IF} with the new config")
            else:
                try:
                    units.start_unit(ctx, ctx.cfg.WG_IF, changed, ask=not was_up)
                except Declined:
                    raise           # no to "Bring up wg0 now?": no PostUp ran, nothing to remove
                except BaseException:
                    # Only if wg0 didn't come up: answering no to a restart leaves a
                    # running wg0 (and its rules) alone.
                    if not ops.wg_up(ctx):
                        ctx.out.error(f"removing partially applied {ctx.cfg.WG_IF} routing/NAT rules")
                        run_down_hooks(ctx)
                    raise
    if not restarting and not changed and ops.wg_up(ctx):
        restart_if_drifted(ctx)
    if ops.wg_up(ctx) and not ctx.runner.dry_run:
        # wg0's PostUp made the device chains empty: don't leave them to the watchdog.
        ctx.out.log("Static addresses and groups")
        devices.apply_now(ctx)
    guard_default_route(ctx)
    for w in WATCHDOGS:
        if not w.jumps_only:   # exits.sync sees to the others
            units.write_watchdog(ctx, w.name)
    exits.sync(ctx)
    unnumbered = [d for d in ctx.snap.device_names() if ctx.snap.device_number(d) is None]
    if unnumbered:
        ctx.out.info(f"no static address yet: {' '.join(unnumbered)} "
                     "(wgt-ctl devices sync, or here: wgt device set <device>)")
    if ctx.cfg.server_number is None or ctx.cfg.number_word == OLD_NUMBER:
        ctx.out.info(f"server number: {config.number_text(ctx.cfg.number_word)}; give it one: "
                     f"{config.number_hint(ctx.cfg.SERVER_NAME)}")
    # Last, so a setup that stopped part-way doesn't count as set up.
    ops.state_set(ctx, SETUP_DONE, "1")
    ops.state_unset(ctx, LEGACY_SETUP_DONE)
    ctx.out.line()
    ctx.out.info(f"REMINDER: open UDP {ctx.cfg.WG_PORT} in your VPS provider's firewall / security group.")
    ctx.out.info("Next: wgt client add <device> (makes <device> and warp.<device>)")


def cmd_number(ctx: Ctx, words: List[str]) -> None:
    """wgt number [<n>]: this server's number (--tsv: as its state file has it, for
    wgt-ctl); with <n>, give or change it: setup runs with it, and its apply moves wg0's
    static addresses, rules and own address to 10.9.<n>.0/24 at once (nothing answers on
    the old network after). Configs whose header changes are listed until re-sent."""
    usage = f"wgt number [<{SERVER_FIRST}-{SERVER_LAST}>] [--tsv]"
    ops.no_more_words(words[1:], usage)
    have = ctx.cfg.number_word
    if not words:
        ctx.out.line(have if ctx.args.tsv else f"server number: {config.number_text(have)}")
        return
    if not config.valid_server_number(words[0]):
        raise WgtError(f"usage: {usage}")
    if not ops.is_set_up(ctx):
        raise WgtError(f"not set up here yet: wgt setup --server-number {words[0]}")
    if words[0] == have and ops.wg_up(ctx) and not checks.Tests(ctx).wg0_drift() \
            and store.entries(ctx.files.read(ctx.cfg.wg_conf)) == store.entries(ops.render_wg_conf(ctx)):
        ctx.out.info(f"already: server number {config.number_text(have)}")
        return
    # Saved but not (all) applied, a run stopped part way, say: setup finishes it.
    ctx.args.server_number, ctx.args.renumber = words[0], True
    cmd_setup(ctx, [])


def cmd_rollback(ctx: Ctx, words: List[str]) -> None:
    """Undo setup: stop everything, remove every rule, restore original files;
    --purge also deletes keys, clients, WARP accounts and jumps."""
    ops.no_more_words(words, "wgt rollback [--purge]")
    ops.lock_unless_asking(ctx)
    cfg = ctx.cfg
    ctx.runner.step(f"Roll back: stop {cfg.WG_IF}, {cfg.WARP_IF} and jumps, remove routing/NAT/firewall "
                    "rules, restore original files", "wgt setup")
    if ctx.args.purge:
        ctx.out.warn("--purge also deletes the WARP accounts, server and device keys, configs and "
                     "jumps (irreversible)")
    ops.confirm_then_lock(ctx, "Proceed with rollback?")
    # Through a lost ssh session (stopping wg0 can be what drops it): a rollback killed
    # part way would leave rules and forwarding behind on a server still marked set up.
    with ops.ignoring(signal.SIGHUP):
        _rollback_steps(ctx)


def _rollback_steps(ctx: Ctx) -> None:
    cfg = ctx.cfg
    state = ctx.snap.state   # the host facts, before the steps below reload ctx.snap
    _stop_everything(ctx)
    _remove_rules(ctx)
    _remove_units(ctx)
    _restore_forwarding(ctx, state)
    _restore_host_files(ctx)
    configs = [cfg.wg_conf, cfg.warp_conf]
    configs += [path for e in ctx.snap.exits for path in (ctx.paths.px_conf(e.code), ctx.paths.wx_conf(e.code))]
    for path in configs:
        ctx.files.restore_original(path, remove_new=ctx.args.purge)
    if ctx.args.purge:
        _purge(ctx)
    else:
        _keep(ctx)
    ctx.out.log("Rollback done; the main routing table was never changed")


def _stop_everything(ctx: Ctx) -> None:
    """The watchdogs first (they'd bring things back), then jumps, wg0, warp."""
    r, cfg = ctx.runner, ctx.cfg
    timers = [f"{name}.timer" for name in ALL_WATCHDOGS
              if os.path.exists(ctx.paths.unit_file(f"{name}.timer"))]
    if timers:
        r.run(["systemctl", "disable", "--now", *timers], check=False)
    for e in ctx.snap.exits:
        exits.down(ctx, e)
    for ifc in (cfg.WG_IF, cfg.WARP_IF):
        r.run(["systemctl", "disable", "--now", f"wg-quick@{ifc}"], check=False)
    for ifc in (cfg.WG_IF, cfg.WARP_IF):
        if live.if_exists(r, ifc):
            r.run(["ip", "link", "del", "dev", ifc])


def _remove_rules(ctx: Ctx) -> None:
    """wg0's PostDown (routing, NAT, firewall) run directly, and the ufw rules setup added."""
    run_down_hooks(ctx)
    if units.ufw_recorded(ctx):
        left = units.close_firewall(ctx, rules.out_ifs(ctx.cfg, ctx.pub_if, ctx.snap.exits), port=True)
        if left:
            # close_firewall kept them in UFW_PORTS for a later rollback or setup
            # (--purge deletes the record, hence the warning).
            ctx.out.warn(f"ufw didn't close {', '.join(p + '/udp' for p in left)} (ufw delete allow <port>/udp)")
        else:
            ops.state_unset(ctx, "UFW")


def _remove_units(ctx: Ctx) -> None:
    """wg0's boot-order drop-in and the watchdog timers."""
    cfg, files = ctx.cfg, ctx.files
    files.restore_original(cfg.dropin, remove_new=True)
    files.remove_empty_dir(cfg.dropin_dir)
    for name in ALL_WATCHDOGS:
        units.remove_timer(ctx, name)
    files.remove_markers(ctx.paths.warp_marker)
    ctx.runner.run(["systemctl", "daemon-reload"])


def _restore_forwarding(ctx: Ctx, state: Optional[str]) -> None:
    """The system files setup wrote (sysctl, logrotate, networkd) and the forwarding
    values recorded before setup."""
    r = ctx.runner
    ctx.files.restore_original(ctx.paths.sysctl_file, remove_new=True)
    ctx.files.restore_original(ctx.paths.logrotate_file, remove_new=True)
    ctx.files.restore_original(ctx.paths.networkd_file, remove_new=True)
    ctx.files.remove_empty_dir(os.path.dirname(ctx.paths.networkd_file))
    fwd, fwd6, ra = (store.state_get(state, k) for k in ("ORIG_IP_FORWARD", "ORIG_IP6_FORWARD", "ORIG_ACCEPT_RA"))
    if fwd:
        r.run(["sysctl", "-q", "-w", f"net.ipv4.ip_forward={fwd}"])
    # Not fatal: the kernel's IPv6 may have gone since setup (ipv6.disable=1), and a rollback
    # stopped here would stop at the same place every time.
    if fwd6 and r.run(["sysctl", "-q", "-w", f"net.ipv6.conf.all.forwarding={fwd6}"], check=False)[0] != 0:
        ctx.out.warn(f"could not restore net.ipv6.conf.all.forwarding={fwd6}")
    if ra:
        r.run(["sysctl", "-q", "-w", f"{render.accept_ra_key(host.pub_if(state, ctx.facts))}={ra}"], check=False)


def _restore_host_files(ctx: Ctx) -> None:
    """What offer_hostname changed: the hostname (unless renamed again since, by someone
    else), /etc/hosts and the cloud-init file. The name first: a stop after it leaves the
    records, and a re-run finds the name already back and restores the files."""
    orig, set_to = (store.state_get(ctx.snap.state, k) for k in (ORIG_HOSTNAME, SET_HOSTNAME))
    if orig and set_to:
        now = ctx.facts.hostname
        if now in (set_to, orig):          # orig: a rollback stopped after the name, rerun
            if now == set_to:
                ctx.runner.run(["hostnamectl", "set-hostname", orig])
                ctx.out.info(f"hostname {now} -> {orig}")
            # setup's own edit undone in the file as it is now, not an old copy put back:
            # what was added to /etc/hosts since (cloud-init, other tools) stays.
            hosts = store.read_text(ctx.paths.hosts_file)
            if hosts is not None:
                back = hosts
                for new, old in ((set_to, orig), (set_to.split(".")[0], orig.split(".")[0])):
                    back = re.sub(rf"(?<![\w.-]){re.escape(new)}(?![\w-])", old, back)
                if back != hosts:
                    ctx.files.write(ctx.paths.hosts_file, 0o644, back)
        else:
            ctx.out.warn(f"hostname is {now}, not the {set_to} setup set: left as is (it was {orig})")
    else:
        # Set up before the names were recorded: only the copy setup took can put it back.
        ctx.files.restore_original(ctx.paths.hosts_file, remove_new=False)
    ctx.files.restore_original(os.path.join(ctx.paths.cloud_cfg_dir, HOSTNAME_CFG), remove_new=True)
    ops.state_unset(ctx, ORIG_HOSTNAME, SET_HOSTNAME)


def _purge(ctx: Ctx) -> None:
    """--purge: delete everything setup made (originals were restored already)."""
    cfg, files, p = ctx.cfg, ctx.files, ctx.paths
    # The change copies hold old keys.
    files.remove_tree(p.change_dir)
    files.remove_empty_dir(p.backup_dir)
    # Configs carrying our marker are ours (a restored original never does).
    for path in (cfg.wg_conf, cfg.warp_conf):
        text = store.read_text(path)
        if text is not None and MARKER in text:
            files.remove(path)
    files.remove(p.server_key, p.server_pub, p.client_db, p.disabled_db, p.disabled_all_db, p.state, p.backup_map,
                 p.exit_db, p.exit_routes_db, p.device_db, p.handshake_db, p.resend_db)
    for d in (p.wgcf_dir, p.wgcf_scratch(p.wgcf_dir), p.client_dir, p.psk_dir, p.exit_dir):
        files.remove_tree(d)
    files.remove(p.wgt_link)
    ctx.out.info(f"left installed: packages and {p.wgcf_bin}")


def _keep(ctx: Ctx) -> None:
    """Without --purge: mark the server not set up, keep keys, clients and accounts."""
    p = ctx.paths
    ops.state_unset(ctx, *SET_UP_KEYS)   # not set up any more (wgt client and restore check this)
    kept = f"keys, clients ({p.client_db}, {p.client_dir})"
    if os.path.isdir(p.wgcf_dir):
        kept += f", WARP account ({p.wgcf_dir})"
    if ctx.snap.exits:
        kept += f", jumps ({p.exit_dir})"
    ctx.out.info(f"kept: {kept} (rollback --purge removes them)")
