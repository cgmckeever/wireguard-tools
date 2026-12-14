# CLAUDE.md — working on wireguard-tools

`wgt` runs on Linux servers (from a clone at `/opt/wireguard-tools`); `wgt-ctl`
drives them from this machine. README.md says what it does, DEVELOPING.md how
the code is laid out and the conventions it keeps. This file is what the code
promises to things outside it, and how to change it without breaking them.

**This file is the authority for working in this repo.** Other rules an agent works under (a coordination process, global agent instructions) may extend it with their own steps and habits; where one conflicts with this file, this file wins.

## Contracts

**The shared store with wireguard-tunnels**: `$WG_CONFIG_HOME` as written (no `~`
expansion, as there; absolute, or refused), else `~/wg-tunnels` (`wgt/ctl/home.py` has the
layout; `tunnels.py`, `jumpfiles.py`; pinned by `tests/test_tunnels_store.py`). It holds
everything private this machine keeps, and the checkout holds none of it (no
`.gitignore` hides any). The other side's rules are in that repo's `wgtun/store.py`
(`sweep_owned`).

- **Writes** `devices/<device>/config/<server>.<config>.conf`, the server's file
  as is, starting `# wireguard-tools client: <config> on <server>` (`<server>`
  is the server's own SERVER_NAME from that line). Folders 0700, files 0600.
  Replaced text and copies the server no longer has become
  `config/backups/<file>.<YYYYmmdd-HHMMSS>.bak` (`.<n>.bak` for the nth more
  within that second; `backups/` 0700, and a link or file by that name is
  refused before anything changes). Older `.bak` files beside the configs
  stay where they are. A file of that name that isn't a copy is
  refused, never overwritten.
- **Its own, beside them:** `fleet/servers/<server>/login` (the server list:
  one `user@host [/checkout]` line; listed when present, in name order; nord.sh
  offers the same servers), `fleet/servers/<server>/backups/` (fetched
  archives), `fleet/device-list.json` (static numbers), `fleet/server-list.json` (server numbers), `fleet/pucknet.json` (pucknet's secret, never copied to a box, and each box's slot: `wgt/ctl/pucknet.py`) and `fleet/appliances/<name>/`,
  one per box you own and place: `README.md` (the person's, with one block the tools
  keep), `wifi.conf` (the box's one list, whatever its roles; `!` before a line: kept, not joined), `log/` (wrt-ctl log: `<name>.<stamp>.log`, the newest `LOG_KEEP`), `ap.conf` (what an OpenWrt box
  broadcasts), `puck/` (tpk-ctl:
  `puck.conf`, `gateways/<gateway>.conf`) and `router/` (wrt-ctl: `router.conf`,
  `backups/`; that router's tunnels are its device's `devices/<name>/config/`, read,
  never written). The old `fleet/pucks/` and `fleet/openwrt/` are moved there once
  (`home.migrate_appliances`). wireguard-tunnels reads
  the logins' presence, and nord.sh reads and writes servers' `carriers/`.
- **Reads** `fleet/servers/<server>/carriers/*.conf` (jump-add). It also makes
  that folder (init, sync), deletes the server's folder when nothing is left in
  it (remove: forget drops the login, and backups or jump files keep it), and writes a
  `# jump: <code> <provider> <place>` line into a file on its first push (provider one
  word, `store.valid_provider`; `-` for none). nord.sh writes the same line, with the same code rule
  (`store.valid_exit_code`; a new code also isn't `all`, `store.new_exit_code`,
  which nord.sh's `xxx-cc`/`nd-cc` never are). Each push also makes the folder 0700 and the file
  0600 (they hold private keys).
- **Never touches** `config/warped.*` (the sweep's: they keep the carrier's key
  and header line, so only the name tells them apart) or
  `config/warp.<device>.conf` (the sweep's WARP alone). `tunnels.sweep_owned`
  is the same rule as theirs, without case on both sides (the Mac's file system
  ignores it; pinned by the same examples in both repos' tests): those names
  are never matched, and a config that would land on one (a server named
  `warp`) is refused. Nor anything else in the store.
- **READMEs:** `devices/README-tools.md` and `fleet/README-tools.md`
  (`home.write_readmes`, from `wgt/ctl/readmes/`), written when missing and
  never changed, except an earlier template still unedited (by checksum), which
  becomes the current one; wireguard-tunnels writes its own `devices/README-tunnels.md`.
  Nothing that lists `devices/` takes a file for a device.
- **UTF-8.** wireguard-tunnels refuses a config that isn't. A copy is the
  server's file byte for byte, so the server's files are kept UTF-8: a jump
  label is made so where it comes in and where it's read (`store.one_line`),
  and `jump add` rewrites its configs' `# exit:` line. Delivery warns about any
  that still isn't, naming that `jump add`.
- **Matching** a local file to a server's config: the same private key (rename
  keeps keys), else the same header line. A matched file keeps its name.
  Retiring needs the server's complete list, a header naming this server, and a
  key no live config has.
- **Passed straight through.** The WireGuard app, `tunnel.sh` and `singbox.sh`
  run a config's settings as written, PersistentKeepalive included: what this
  repo writes is what every device runs. They also read two header lines:
  `# wireguard-tools client:` (tunnel.sh extract leaves those files alone) and
  `# device-network:` (the sweep routes it through a carrier).

**The servers** (`~/wg-tunnels/fleet/servers/<server>/login`). dengar, ig88 and boba are live:
people's traffic runs through them. bossk is the throwaway for anything
destructive (`tools/trial.sh`, setup/rollback, restore, `--new-server-keys`).
Live servers are never used for those. `wgt-ctl all` means every listed
server, bossk too.

**What's already out there**, which a change must keep reading:

- Client configs (`templates/client.conf.tmpl`): the header lines above, then
  `Key = value` lines, which setup rewrites in place on existing configs.
- The server's files and their formats (the list is at the top of
  `wgt/store.py`), and names running servers have: `exits/<code>.proton.conf`,
  `px-`/`wx-<code>`, `exits.db`, `WARP=` in the state file for setup done,
  pre-`NAMES` archives (`restore --old-names`).
- Backups: `wireguard-tools.<host>.<stamp>.tar.gz`, absolute paths, with
  `wg-tools.state` inside (`backup.check_archive`). `wgt-ctl backup` and
  `move` fetch the newest by that name (`rebuild.fetch_backup`).
- `wg0.conf`, hooks and rules, pinned byte for byte by `tests/golden/` (a
  change restarts wg0 at each server's next setup: roll it out as README's Updating
  servers says, pull and setup together, one server at a time, bossk first).
- The history, `/var/log/wireguard-tools.log` (and logrotate's `.N`, `.N.gz`):
  one line per change, `<UTC time> <tag>: <what>  [<command>; <from>]`, oldest
  first. `wgt history` reads it back, `restore` joins an archive's ahead of the
  server's own, and people read it: add to a line, don't reshape it. A server
  set up before `HISTORY_MONTHS` has no such key saved: 12 applies.
- `wgt-ctl` assumes every server runs a recent `wgt`: pull everywhere first.
- A server's number: `SERVER_NUMBER` in the state file (1-254, `none`); a server
  set up before numbers has no key and runs as 8 (`old-8`), which nothing counts
  as a given number. `clients.resend` lists configs whose `# device-network:`
  changed. Archives without the key are refused, naming `PRE_NUMBER_COMMIT`.
- The address ranges in `NETWORKS.md` (each server's `WG_SUBNET`, the devices'
  `10.9.S.0/24` in `10.9.0.0/16`, tunnel-puck's `10.98.n`, `10.99.0`, `10.100.n`, `10.101.n`, pucknet's `10.102.0`, `10.102.n`): running servers and
  pucks hold them. A new range goes there first, kept clear of the others by a check.

## Rules

1. **One home per rule.** Here: the module that owns it,
   by DEVELOPING.md's layout; on OpenWrt, `openwrt-lib.sh` for what its scripts share.
2. **Change a rule everywhere it's read.** Here that means every reader and
   writer of the same files, formats or server state, in both repos when the store
   is involved.
3. **Commits:** one concern each, saying why.
4. **Verify, don't assume.** `./test.sh all` (CI runs it; the pre-commit hook too when a commit touches the box scripts, else `./test.sh quick`, without the shell tests;
   `./test.sh hooks` turns it on), plus FakeRunner, fakehost and `--dry-run`
   where they apply; a new test is seen to fail without its change. Say what
   tests can't cover: real `ip`/`iptables`, timing, signals and systemd need bossk.
5. **Live-system caution.** Never run `wgt-ctl`, `wgt`, `tpk-ctl` or `wrt-ctl`
   against a real server, puck or router without asking first, read-only ones
   (`tools/render-diff.sh`, `summary`, `check`) included.
6. **Constraints.** Stdlib only; Python 3.8 on servers (CI runs it). Private
   keys never on a command line or in a log: files or stdin.
7. **Test clients are named `test-<something>`** (`test-phone`, `test-tab`), on
   any server, by wgt, wgt-ctl, tunnel-puck, wrt-ctl or `tools/trial.sh`. Every config
   is delivered to `~/wg-tunnels/devices/<device>/config/`, where an unmarked
   test device looks like a real one and nobody knows whether to keep it.
   Real devices are named for what they are (`iphone`, `steve`), and only when
   the person asks for one.

   **Remove test configs properly when the test is done**, unless there's a
   reason to keep them: then say which ones and why, and remove them as soon
   as that reason is gone. Properly means everywhere they went:
   - on the server: `wgt-ctl <server> client remove <config>` (that also drops
     the device's number once it has no configs left);
   - on this machine: wgt-ctl moves the copy in `~/wg-tunnels` to
     `config/backups/` as a `.bak`; delete those, and the device's folder once nothing else is in it;
   - what the test added for them: a jump, a tunnel-puck gateway (`tpk-ctl
     <puck> gateway remove <gateway>`), a wrt test router's settings and tunnels
     (`wrt-ctl <router> undo`, then `fleet/appliances/<router>/`, or only its `router/`
     if the box is a puck too), QR images.

   A test that stops part-way still cleans up what it made before it stops.
