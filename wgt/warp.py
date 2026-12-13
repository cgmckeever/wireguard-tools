"""Cloudflare WARP: the wgcf tool, account registration and the WARP tunnel
configs (warp.conf, and each jump's wx-<code>.conf)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from typing import TYPE_CHECKING, Callable, List, Optional

from . import host, render, rules, store
from .errors import WgtError

if TYPE_CHECKING:
    from .ctx import Ctx


Fetch = Callable[[str, int], bytes]   # (url, timeout seconds) -> body


def install_wgcf(ctx: Ctx, reinstall: bool = False, fetch: Optional[Fetch] = None) -> bool:
    """Download wgcf for this architecture from GitHub, check it, install it
    (unless a working one is there and not <reinstall>). False if it can't be
    fetched (setup can carry on without WARP); a checksum mismatch is fatal.
    <fetch> replaces the download (tests)."""
    fetch = fetch or _fetch
    p = ctx.paths
    if os.access(p.wgcf_bin, os.X_OK) and ctx.runner.ok([p.wgcf_bin, "--help"]) and not reinstall:
        ctx.out.info(f"wgcf present: {p.wgcf_bin}")
        return True
    version = os.environ.get("WGCF_VERSION", "latest")
    arch = ctx.runner.query(["dpkg", "--print-architecture"]).strip() or "amd64"
    ctx.runner.step(f"Install wgcf ({version}, linux_{arch}) to {p.wgcf_bin}", f"rm {p.wgcf_bin}")
    if ctx.runner.dry_run:
        ctx.out.info("[dry-run] would download from github.com/ViRb3/wgcf releases")
        return True
    api = ("https://api.github.com/repos/ViRb3/wgcf/releases/latest" if version == "latest"
           else f"https://api.github.com/repos/ViRb3/wgcf/releases/tags/{version}")
    try:
        rel = json.loads(fetch(api, 30))
    except (OSError, ValueError):
        ctx.out.warn(f"cannot reach GitHub releases API ({api})")
        return False
    urls = [a.get("browser_download_url", "") for a in rel.get("assets", [])]
    url = next((u for u in urls if u.endswith(f"_linux_{arch}")), "")
    if not url:
        ctx.out.warn(f"no linux_{arch} asset in wgcf release {version}")
        return False
    sums_url = _sums_url(urls, url)
    try:
        data = fetch(url, 120)
    except OSError:
        ctx.out.warn(f"download failed: {url}")
        return False
    _verify(ctx, data, _published_sha256(fetch, sums_url, os.path.basename(url)))
    if not _install_binary(ctx, data):
        return False
    ctx.out.info(f"installed {os.path.basename(url)}")
    return True


def _sums_url(urls: List[str], url: str) -> str:
    """The release's checksums for the binary at <url>: its own <binary>.sha256 if
    published, else a file of checksums, else any other sha256 asset ("" if none). Not
    simply the first that mentions sha256: another platform's own .sha256 doesn't list
    this binary, and that stops the install."""
    return (next((u for u in urls if u == url + ".sha256"), "")
            or next((u for u in urls if re.search(r"checksums", u, re.I)), "")
            or next((u for u in urls if re.search(r"sha256", u, re.I)), ""))


def _published_sha256(fetch: Fetch, sums_url: str, name: str) -> str:
    """The sha256 to expect for <name>: WGCF_SHA256 if set (pinning), else the
    release's checksums file; "" if it publishes none. One it publishes but we
    can't read, or that doesn't list <name>, stops the install: an unverified
    binary would run as root."""
    pinned = os.environ.get("WGCF_SHA256", "")
    if pinned or not sums_url:
        return pinned
    own = sums_url.endswith("/" + name + ".sha256")   # the binary's own: it may hold the hash alone
    try:
        for line in fetch(sums_url, 30).decode().splitlines():
            fields = line.split()
            if (len(fields) == 2 and fields[1].lstrip("*") == name) or (own and len(fields) == 1):
                return fields[0]
    except (OSError, UnicodeDecodeError) as e:   # not text: unreadable too, not a traceback
        raise WgtError(f"cannot fetch wgcf's checksums ({sums_url}): {e}; set WGCF_SHA256 to pin one") from None
    raise WgtError(f"wgcf's checksums ({sums_url}) don't list {name}; set WGCF_SHA256 to pin one")


def _verify(ctx: Ctx, data: bytes, want: str) -> None:
    """A checksum mismatch is fatal; none published is only a warning."""
    got = hashlib.sha256(data).hexdigest()
    if not want:
        ctx.out.warn(f"release publishes no checksums; set WGCF_SHA256={got} to pin this binary")
    elif got != want:
        raise WgtError(f"wgcf checksum mismatch (got {got}, want {want})")
    else:
        ctx.out.info(f"sha256 verified: {got}")


def _install_binary(ctx: Ctx, data: bytes) -> bool:
    """Install the downloaded wgcf, if it runs here. Tried beside where it goes, not
    in /tmp: a /tmp mounted noexec would make every download "not run"."""
    d = os.path.dirname(ctx.paths.wgcf_bin)
    fd, tmp = tempfile.mkstemp(dir=d if os.path.isdir(d) else None, prefix=".wgcf.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o755)
        if not ctx.runner.ok([tmp, "--help"]):
            ctx.out.warn("downloaded wgcf does not run")
            return False
        ctx.runner.run(["install", "-m", "755", tmp, ctx.paths.wgcf_bin])
        return True
    finally:
        os.remove(tmp)


def _fetch(url: str, timeout: int) -> bytes:
    """GET <url> (GitHub's API wants a User-Agent). urllib is imported here, not at
    the top: the watchdogs import this module and run every 10s, and it's most of
    what importing them would cost."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "wireguard-tools"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def register(ctx: Ctx, directory: Optional[str] = None, regenerate: bool = False, home: str = "") -> bool:
    """Register a WARP account and generate its WireGuard profile (once) in
    <directory> (default the main one; each jump has its own; with
    <regenerate> the profile is made again from the same account). False if
    WARP refuses (setup can carry on without WARP). <home>: the account's own
    directory when <directory> is a scratch one removed afterwards (warp rotate):
    wgcf's log goes there, and the hints name it, so neither points at what's gone."""
    d = directory or ctx.paths.wgcf_dir
    home = home or d
    log = os.path.join(home, "wgcf.log")
    if not ctx.runner.dry_run:
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.makedirs(home, mode=0o700, exist_ok=True)
    if os.path.isfile(ctx.paths.wgcf_account(d)):
        ctx.out.info(f"WARP account exists ({ctx.paths.wgcf_account(d)}); not re-registering")
    else:
        ctx.runner.step(f"Register a free WARP account in {d} (accepts Cloudflare's WARP terms)", f"rm -rf {d}")
        if not ctx.runner.dry_run and not _wgcf(ctx, d, ["register", "--accept-tos"], log, append=False):
            ctx.out.warn(f"wgcf register failed; see {log}. WARP may refuse registrations from some server IPs:\n"
                         "       retry later (re-run 'wgt setup'), or register on another machine and copy\n"
                         f"       wgcf-account.toml and wgcf-profile.conf into {home}/\n"
                         "       (see TROUBLESHOOTING.md, Register WARP on another machine)")
            return False
    if os.path.isfile(ctx.paths.wgcf_profile(d)) and not regenerate:
        ctx.out.info("WARP profile exists")
        return True
    ctx.runner.step("Generate WARP WireGuard profile", f"rm {ctx.paths.wgcf_profile(d)}")
    if not ctx.runner.dry_run:
        if not _wgcf(ctx, d, ["generate"], log, append=True):
            ctx.out.warn(f"wgcf generate failed; see {log}")
            return False
        for f in os.listdir(d):
            os.chmod(os.path.join(d, f), 0o600)
    return True


def _wgcf(ctx: Ctx, d: str, args: List[str], log: str, append: bool) -> bool:
    """Run wgcf in <d>, output to <log>."""
    return ctx.runner.run_logged([ctx.paths.wgcf_bin, *args], log, cwd=d, append=append)


def conf_text(ctx: Ctx, profile: str, e: Optional[store.Exit] = None,
              warn: Callable[[str], None] = lambda m: None) -> str:
    """warp.conf, or jump <e>'s wx-<code>.conf, from a wgcf profile's text: what setup
    writes, and what `wgt debug` shows for tools/render-diff.sh."""
    table, mark = (rules.exit_wtable(e), rules.exit_mark(e)) if e else (None, None)
    return render.render_warp_conf(ctx.cfg, profile, ctx.facts.has_ipv6, host.resolve4,
                                   table=table, mark=mark, warn=warn)


def render_profile(ctx: Ctx, profile_path: str, e: Optional[store.Exit] = None) -> str:
    """conf_text from a profile file, which must exist."""
    profile = store.read_text(profile_path)
    if profile is None:
        raise WgtError(f"missing {profile_path}")
    return conf_text(ctx, profile, e, warn=ctx.out.warn)
