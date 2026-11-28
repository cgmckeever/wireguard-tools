"""gateway.sh's functions under set -eu, as it runs them on a server: each test pulls one
function out of the script and runs it with stand-ins for the commands it calls (ip,
iptables), with the box's shell (the OpenWrt harness's: BusyBox sh, else dash)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from openwrt.harness import SHELL, TPK

GATEWAY = (TPK / "gateway.sh").read_text()


def func(name: str) -> str:
    """<name>'s definition in gateway.sh: a one-line one, or from `name() {` to its `}`."""
    m = re.search(rf"^{name}\(\) \{{.*?\}}$" if f"\n{name}() {{ " in GATEWAY else rf"^{name}\(\) \{{\n.*?^\}}$",
                  GATEWAY, re.M | re.S)
    assert m, name
    return m.group(0)


def run(body: str, *funcs: str) -> subprocess.CompletedProcess:
    script = "set -eu\n" + "\n".join(func(f) for f in funcs) + "\n" + body
    return subprocess.run([*SHELL, "-c", script], capture_output=True, text=True)


def test_prune_goes_on_when_the_last_rule_del_fails(tmp_path: Path):
    """M5: a del that failed on the loop's last pass (the rule already gone) ended prune under
    set -e in dash (Debian's sh: the loop is a pipeline's last part), before the DNS
    redirects were looked at."""
    stubs = r"""
log() { printf '==> %s\n' "$*" >&2; }
ip() {
    if [ "$1 $2" = "rule show" ]; then
        printf '21000:\tfrom 10.0.0.9 iif wg0 lookup 5\n21000:\tfrom 10.0.0.8 iif wg0 lookup 5\n'
    elif [ "$1 $2" = "rule del" ]; then
        [ "$6" != 10.0.0.8 ]                     # already gone
    fi
}
iptables() {
    if [ "$3" = -S ]; then
        echo "-A PREROUTING -s 10.0.0.7/32 -i wg0 -p udp -m udp --dport 53 -j DNAT --to-destination 10.99.0.1"
    else
        echo "IPT $*" >&2
    fi
}
ip6tables() { return 1; }
WG_IF=wg0 PRIO_ROUTE=21000 PRIO_KILL=21001 PUCK_LINK=10.99.0.1 CLIENT_IPS="" CLIENT_IP6S="" TPK_DISABLED=no
prune
echo END
"""
    r = run(stubs, "listed", "prune")
    assert r.returncode == 0, r.stderr
    assert "removed rule 21000 for 10.0.0.9" in r.stderr and "for 10.0.0.8" not in r.stderr
    assert "IPT -t nat -D PREROUTING -s 10.0.0.7/32" in r.stderr and "removed the DNS redirect for 10.0.0.7" in r.stderr
    assert r.stdout == "END\n"


EXIT_OPENWRT = (TPK / "exit-openwrt.sh").read_text()

NFT_FAKE = r"""
nft() {
    case "$1 $2" in
        "list table") [ -n "${HAVE_TABLE:-}" ] ;;
        "list chain") [ "$5" = input ] && printf '%s\n' "${INPUT_CHAIN:-}"; return 0 ;;
        "-f -") echo "--- transaction"; cat ;;
        *) echo "nft $*" ;;
    esac
}
"""


def nft_base(tmp_path: Path, **env: str) -> str:
    # Run from a folder holding files named like the patterns: nothing may glob them.
    for name in ("wgpke_x", "wgpka_x", "wgpkl_x"):
        (tmp_path / name).write_text("")
    script = ("set -eu\n" + NFT_FAKE + EXIT_OPENWRT + "\n"
              + "".join(f"{k}='{v}'\n" for k, v in env.items()) + "nft_base\n")
    r = subprocess.run([*SHELL, "-c", script], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_new_table_drops_an_exit_without_its_input_chain_from_the_start(tmp_path: Path):
    """H2: what reaches the puck from a wgpke_/wgpka_/wgpkl_ interface not yet in @inputs is
    dropped, in the same transaction as the table. The link, wgpk_<gateway>, isn't."""
    out = nft_base(tmp_path)
    lines = out.split("--- transaction\n", 1)[1].splitlines()
    i = lines.index("add rule inet tunnel_puck input iifname vmap @inputs")
    assert lines[i + 1:i + 4] == [f'add rule inet tunnel_puck input iifname "{p}_*" drop'
                                  for p in ("wgpke", "wgpka", "wgpkl")]
    assert not any('input iifname "wgpk*"' in x or 'input iifname "wgpk_' in x for x in lines)


def test_a_table_from_before_gets_the_input_drops_once(tmp_path: Path):
    old = nft_base(tmp_path, HAVE_TABLE="1", INPUT_CHAIN="iifname vmap @inputs")
    assert [x for x in old.splitlines() if "input iifname" in x and "drop" in x] == [
        f'nft add rule inet tunnel_puck input iifname {p}_* drop' for p in ("wgpke", "wgpka", "wgpkl")]
    have = "\n".join(["iifname vmap @inputs"] + [f'iifname "{p}_*" drop' for p in ("wgpke", "wgpka", "wgpkl")])
    again = nft_base(tmp_path, HAVE_TABLE="1", INPUT_CHAIN=have)
    assert not [x for x in again.splitlines() if "input iifname" in x]
