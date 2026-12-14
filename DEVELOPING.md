# Developing wireguard-tools

How the code is laid out, the conventions it keeps, the templates, and how it is tested.
README.md covers using it; [Updating servers](README.md#updating-servers)
covers rolling a change out. [NETWORKS.md](NETWORKS.md) lists every address range
the tools use: a new one goes there, and in the code that owns it, with a check
keeping it clear of the others.

## Layout

```
wgt/                      the package (Python 3.8+, standard library only)
  cli.py                  wgt: usage, dispatch, log, history, the hidden `debug` render
  ctx.py                  the command line (Args) and what every command gets (Ctx)
  ctl/                    wgt-ctl, from your own machine: main and per-server dispatch (__init__.py),
                          ~/wg-tunnels' layout (home.py, and its one-time move to fleet/appliances/: migrate_appliances),
                          an appliance's README block (appliance.py), what the appliance tools share (applctl.py:
                          messages, settings files, the Wi-Fi lists and passwords, dry runs; applwifi.py: the wifi, ap, https, port and lan
                          commands, given each tool's box; pucknet.py: pucknet's fleet file, slots, keys (by x25519.py) and its
                          command, either tool's), the server list and ssh (remote.py), desktop notifications for --alert
                          (notify.py), the numbered menu a person gets from each tool run with no arguments at a
                          terminal (menu.py; wgt-ctl's items: ctlmenu.py, tpk's: tpk/menu.py, wrt's: wrt/menu.py),
                          init (newserver.py), backup, remove and move (rebuild.py), numbers across servers (fleet_cmds.py; fleet.py is its pure part: fleet/device-list.json, servernums.py the servers' own: fleet/server-list.json,
                          no ssh, no files), jump files (jumpfiles.py), ~/wg-tunnels and client config
                          delivery (tunnels.py; plan() is its pure part), the README-tools.md templates home.py
                          writes into the store (readmes/)
  tpk/                    tpk-ctl, tunnel-puck from your own machine: its names, the store's paths and ids.sh's numbers (core.py, which
                          re-exports ctl/applctl.py's shared pieces for its modules),
                          the run's state and settings checks (session.py), reaching the puck and gateways (reach.py:
                          a gateway runs its checkout's `wgt gateway <step>` with only the settings on stdin),
                          the commands (gateway_cmds.py, puck_cmds.py, status.py), main and dispatch (__init__.py)
                          and its help (usage.txt). Pinned by tests/test_tpk_parity.py.
                          What runs on the puck stays shell (appliances/tunnel-puck/scripts/): ids.sh, the one
                          home of a link's names and numbers (tpk-ctl and `wgt gateway` ask it with sh); puck.sh's steps, on
                          puck-lib.sh (shared) and one target per OS, puck-<target>.sh (the functions puck-lib.sh
                          lists; tests/test_puck_targets.py keeps them in step), of which tpk-ctl sends the puck's own.
                          On OpenWrt, appliances/routers/openwrt/scripts/openwrt-lib.sh goes first: the code OpenWrt targets share;
                          its owrt-port (the box's ethernet port, wrt-ctl's too) and luci/ (the Tunnel Puck page)
                          are installed there too. tunnel-puck-exit (the puck's jumps; exit-debian.sh and
                          exit-openwrt.sh, its rules, put in at @rules@) and tunnel-puck-gateway run there as well.
                          tests/test_tpk_settings.py pins the settings files' reading
  wrt/                    wrt-ctl, an OpenWrt router's WireGuard routing, laid out as tpk/ is: its names, the store's paths,
                          the tunnels' names, key fingerprints and config checks (core.py), a sync's firewall and routing
                          rules and its tunnels as uci batches that router.sh applies (rules.py; tests/golden/router/
                          pins what a box ends up with), the run's router: settings, ssh,
                          router.sh, installing (session.py), the commands (commands.py), status's table (status.py), usage
                          and dispatch (__init__.py). It imports nothing of tpk/: what they share is ctl/applctl.py and
                          ctl/applwifi.py. appliances/routers/openwrt/scripts/: router.sh (its steps, after openwrt-lib.sh), the wrt
                          helper it installs (use, kill switch, status; LuCI and the services run it), and
                          luci/. Pinned by tests/test_wrt_parity.py (the same harness as tpk-ctl's)
  const.py, errors.py     paths (Paths, one helper per file) and constants; WgtError
  config.py               settings: flag > env > saved > default, validation
  store.py                the server files: state, clients.db, exits.db (jumps), exits.routes, devices.db, disabled,
                          clients.resend, clients.handshakes, clients.disabled-all, backup record; config
                          names; jump labels (split_label, jump_display)
  net.py, host.py         address maths; host facts and preflight
  rules.py                routing, NAT and firewall lines (wg0 PostUp/PostDown, WARP, jumps, static addresses)
  render.py               wg0.conf, warp.conf, px/wx, client configs, templates
  system.py               Runner (commands, dry-run, journal and the history file), FakeRunner,
                          Files (writes with backups; put, without: files not the server's), marker files
  live.py                 read-only queries: handshakes, rules, tables, units, Cloudflare's trace
  ops.py                  shared operations: lock, confirm, setup checks, state, endpoint, wg0.conf,
                          peers, the client/exit databases, subcommand dispatch
  warp.py, units.py       wgcf and WARP profiles; systemd units (start_unit), watchdog timers, ufw
  server.py               setup, rollback (setup's inverse)
  warp_rotate.py          wgt warp rotate: new WARP accounts
  backup.py               backup, restore (archive checks)
  clients.py              client commands, the clients table (and QR, share), `wgt device`'s dispatch and rename
  devices.py              static device addresses and groups: numbers, `wgt device`'s other verbs, the watchdog's rules
  exits.py                `wgt jump` (alias `exit`) and `wgt tunnel test`: bringing a jump up/down, probing it
  checks.py               test, status, summary
  gateway.py              `wgt gateway`: tunnel-puck's gateway side (the link a puck dials, its routing and kill
                          switch), settings on stdin; its files pinned by tests/golden/gateway/ (gateway.sh's, which it replaced)
  results.py              PASS/FAIL counts shared by `test` and `jump test`
  watchdog.py             the watchdogs (the jump watchdog's rule is the pure `decide`)
  ui.py                   ages, prompts, numbered menus, the clients table's columns
  logview.py              history --follow (tail -F) and log/history --step (the full-screen walk back)
bin/wgt, bin/wgt-ctl, bin/tpk-ctl, bin/wrt-ctl,     launchers (put the checkout on sys.path and call main;
  bin/pucknet                                       bin/pucknet: this computer's route to pucknet, ctl/pucknet_route.py)
templates/                client config and systemd unit templates
docs/                     reference.md: the reference parts of README.md (settings, prompts, what setup does)
appliances/               hardware you own and place (fleet/appliances/ in the store), by role:
  tunnel-puck/            the puck role (a Pi or an OpenWrt router): README, TROUBLESHOOTING, AI-RULES,
                          examples/, scripts/
  pucknet/                the link between the boxes: README, and the helper every box gets
  routers/openwrt/        an OpenWrt router: wrt's scripts (router.sh, the wrt helper, luci/), and
                          scripts/openwrt-lib.sh, what anything on OpenWrt shares (tunnel-puck's
                          OpenWrt target too). Another router OS would be routers/<os>/
tests/                    pytest: unit, golden files, FakeRunner commands, setup -> rollback
tools/                    render-diff.sh (before a deploy), trial.sh and canary-timing.sh (on a staging server; staging.sh their guard)
test.sh, pyproject.toml   tests and lint (sets up .venv on first use); lint settings
.githooks/pre-commit      runs ./test.sh all before each commit touching the box scripts, else ./test.sh quick; a docs-only one, a whitespace check (./test.sh hooks turns it on)
```

## Naming

User-facing, a second hop is a **jump** (`wgt jump`, `--exit <code>`); the
code still says exit (`exits.py`, `store.Exit`, `exits.db`), and files and
interfaces keep their names (`exits/<code>.proton.conf`, `px-`/`wx-<code>`),
so running servers need no migration. Nothing in the routing is Proton-specific:
any single-peer WireGuard config with an IPv4 address is a jump. Only the provider
guess (`render.detect_provider`, and `store.KNOWN_PROVIDERS` for labels from before
providers) knows Proton's and nord.sh's files.

A **client** is a device; each of its **configs** is one clients.db entry
(one peer, key and address) named `[warp.][<jump>.]<device>`
(`store.split_name` / `config_name`). The name is the only record of a
config's exit and WARP: no switch, no side file. Code still says "client" for
an entry (`store.Client`, `clients.py`, `clients.db`). A device's static number
is per device, not per config, so it lives in `devices.db`.

## Conventions

- Errors raise one `WgtError`, which prints `ERROR: ...` and exits 1. If wg0
  won't come back during setup, the rules its failed start applied are removed.
- Every change goes through `Runner` or `Files`, so it is dry-run aware and
  backed up first. `Runner.ok` and `query` are questions and always run: a change
  whose failure you handle yourself is `Runner.attempt`. Keys never reach a log
  line, a command line or a diff: diffs are redacted, and keys are passed through files or stdin. Two
  deliberate exceptions write directly: wg-tools.state and the server keys
  (`system.write_private`: no change copy on every write, only an explicit one
  before `--new-server-keys` replaces them; rollback reads the state rather
  than restoring it), and marker files in /run (`Files.write_marker`, which a dry run skips).
  `wgt gateway`'s files (a puck's link) aren't the server's: `Files.put` writes them beside and
  renames, with no change copy, so rollback neither restores nor removes them.
- Changing commands hold the lock (`ops.take_lock`), which the jump and device
  watchdogs skip their runs for, so a person's answer never waits under it. A
  command that asks first calls `ops.lock_unless_asking` where it would have
  locked (--yes, --dry-run and no terminal still lock there), decides on what it
  read, then `ops.confirm_then_lock` (or `lock_as_seen` on a path that doesn't ask):
  if another command changed the server's files meanwhile, it stops. Questions
  after the first change (setup's restart) stay under the lock. A long check
  (`jump test`, `tunnel test`, `warp rotate`'s traces) holds it only to bring a jump
  up and to put it back (`ops.locked`, in `exits.probing`); the jump's hold file
  keeps the exit watchdog off it in between.
- Database writes go through `ops` (`save_client`, `remove_client`,
  `set_disabled`, `save_exit`, `state_set`...), which reload `ctx.snap`:
  values read from the snapshot before such a call are stale after it.
- Things a test can't fake go through a seam: commands through the Runner
  (wgcf too, via `run_logged`), downloads through `install_wgcf(fetch=)`,
  "now" through `ctx.clock`.
- Type hints throughout (`ctx: Ctx`, imported under `TYPE_CHECKING`);
  `dataclasses` for clients, exits and settings. `./test.sh lint` (ruff,
  mypy) stays clean. Module-level type aliases use `typing.List`/`Optional`:
  they are evaluated at runtime, where 3.8 has no `list[...]` or `X | Y`.
- Output goes through `Out`: `==> ` steps, 4-space info lines, `Out.line` for
  tables, WARN/ERROR on stderr. Only raw payloads (a config, a QR code, the
  debug render, the help text) are written straight to stdout.
- Prompts: standalone questions are indented 4 spaces (`ui.yes`, `ui.ask`), a
  menu's prompt 2 (as its title). Steps start with a verb and carry an
  accurate undo hint.
- Commands refuse leftover words (`ops.no_more_words`). Errors: `usage: ...`
  for missing arguments; `unknown <x> command: ... (see: wgt help)` for a
  wrong one (`ops.dispatch` builds it from the command table).
- Paths come from `Paths` helpers (const.py), never literals, so tests can
  move every one of them into a temp dir.
- Docstrings and comments say why, not what.
- Server settings come only through `setup` and `restore` (`ctx.settings_env`):
  anywhere else one would reach wg0.conf without being saved. `--allowed-ips` on
  `wgt client` is the one exception.
- Commands are safe to re-run after stopping anywhere: a re-run finishes the job
  rather than saying "already done" or "no such config". A write that must not be
  split is one write (`ops.rename_client`), and everything is validated before the
  first write.
- Nothing is asked once wg0 is stopped: whoever answers may be connected through it.
- A new watchdog is a row in `const.WATCHDOGS` and its function in `watchdog.runs`.
- `wgt test` and setup's drift check read what wg0's hooks should have running from
  the hooks themselves (`rules.hook_expectations`), so a new line is checked for free.
- `SETUP_DONE` in the state file is written last and means setup finished; `WARP`
  there means the same on a server that hasn't re-run setup since. `wgt-ctl init`
  reads it to tell a server to adopt from one to finish.
- `wgt-ctl` assumes every server runs a recent `wgt`: pull everywhere first
  (`wgt-ctl all pull`), then use new commands.
- In `wgt/ctl/`, call another module's functions as `remote.ssh(...)`, not by
  importing the name: that's what lets tests replace them.

## Templates

These files are rendered from `templates/`, filling `{{PLACEHOLDER}}`s:

| Template | Becomes |
|----------|---------|
| `client.conf.tmpl` | each `/etc/wireguard/clients/<server>.<name>.conf` |
| `wg-quick-after-warp.conf.tmpl` | the systemd drop-in that starts `wg0` after `warp` |
| `watchdog.service.tmpl`, `watchdog.timer.tmpl` | each watchdog's systemd service and timer |

Edit them to change what every new config gets (e.g. `PersistentKeepalive`).
Changes apply to configs added or rotated afterwards. Keep every placeholder and
each line's `Key = value` form: a placeholder the code doesn't know stops the
command before anything is written, but a deleted one goes unnoticed (configs just
lack that line), and setup can only update lines written that way. Edit them
in your own copy of the repository (a fork) and push, not on a server: servers
update with a fast-forward-only pull, which stops (and changes nothing) on
local edits. `wg0.conf`, `warp.conf` and the jump tunnels (`px-`/`wx-<code>`)
are built in code (`wgt/render.py`, `wgt/rules.py`), since their contents
depend on the routing rules and the config list.

## Tests

```bash
./test.sh                  # all tests (first run sets up .venv with pytest, ruff, mypy); CI runs ./test.sh all on push and pull request
./test.sh -k exit          # just the tests matching "exit" (any pytest option works)
./test.sh lint             # ruff and mypy (settings in pyproject.toml)
./test.sh all              # lint, then the tests in parallel (WGT_JOBS=<n> processes, default the CPUs up to 8; 1: one)
./test.sh quick            # the same without the shell tests (marked shell): the hook's run when no box script changed
./test.sh hooks            # once per clone: each commit runs ./test.sh all, or quick or a whitespace check when it can (below)
tools/render-diff.sh       # read-only: what this checkout would render differently on each server
tools/trial.sh --staging <name> <jump.conf>   # on a staging server: the full cycle, back to clean (a jump in Paris)
tools/canary-timing.sh --staging <name>       # on a staging server: the watchdogs under real timing
```

- **Golden files.** `tests/golden/<case>/` holds the configs, hooks and rules
  rendered from each fixture server in `tests/fixtures/<case>/wg`. A change
  to `wg0.conf`'s settings restarts wg0 at each server's next setup, so they pin
  it byte for byte. (They were first made by the bash version: git tag
  `bash-final`.) For a deliberate rendering change, regenerate them and review
  the diff before committing:

  ```bash
  UPDATE_GOLDEN=1 ./test.sh -k golden && git diff tests/golden
  ```

  The tpk-ctl and wrt-ctl scenario goldens (`tests/golden/tpk/`, `wrt/`: each command's
  output, its ssh calls and the files it wrote) are rewritten with
  `TPK_RECORD=1 ./test.sh -k scenario`; read the diff the same way. The Wi-Fi goldens
  (`tests/golden/wifi/`, tests/test_wifi_golden.py) are rewritten with `UPDATE_GOLDEN=1`.

- **Fixture keys are fake** and look it (`FAKE0001xxx…FAKE=`), so nothing in
  the repo can be mistaken for a real key. New fixtures should do the same.
- **Commands on a fake server.** `make_ctx` (tests/conftest.py) builds the Ctx
  a command gets, on a copy of a fixture server in a temp dir, with every
  system path moved there and a `FakeRunner` that records commands instead of
  running them. `tests/test_server.py` runs a whole `setup` then
  `rollback --purge` this way and checks nothing is left behind.
- **What's true afterwards.** `tests/fakehost.py` is a host that changes as commands
  run: routes, rules, firewall chains, peers, and wg0 going away when stopped.
  `tests/test_invariants.py` uses it to check, after each command in a long journey,
  that what's running is what booting wg0.conf gives, that PostDown leaves nothing
  and that no file outlives its config; to kill each command at every step and check
  a re-run finishes the job; and that a dry run changes nothing at all. **A new
  command or kind of change goes in those lists, and a bug found by a review should
  end as an invariant there**, not a one-off test. An unknown shell line fails the
  fake, so a new hook can't go unnoticed. It only models what we understand `ip` and
  `iptables` to do: `tools/trial.sh` remains the real check.
- **Remote scripts.** ssh is faked, so `test_ctl.py` checks the real ssh options
  with `ssh -G` and the scripts sent to servers with `bash -n`.
- **What runs on an OpenWrt box.** `tests/test_openwrt_shell.py` runs `openwrt-lib.sh`
  with `router.sh` (as `wrt-ctl` streams them) and the `wrt` helper, under BusyBox `sh`
  (OpenWrt's ash) where it's installed, else `dash`. `tests/openwrt/harness.py` gives
  each test a box: a fake `uci` with real staging (`commit`, `revert`, `@type[n]`,
  lists, `batch`), and stand-ins for `iwinfo`, `ubus`, `ip`, `wg`, `ifup` and the rest
  (`tests/openwrt/fakes/`), answering from the box's own state; the scripts' absolute
  paths are pointed into it, and each fake is a shell function (BusyBox runs its own
  `ip`, `ifup` ... ahead of `PATH`). It also runs `sh -n` and shellcheck on every
  script under `appliances/`. CI installs BusyBox and shellcheck; locally shellcheck is
  skipped when it's missing. **A bug in the on-box shell ends as a scenario there.**
- **Live checks.** `tools/render-diff.sh` (read-only, every server) before a
  deploy; `tools/trial.sh` on a throwaway server for the full cycle.
- **A new test is seen to fail** without the change it pins: break the code (or revert the fix),
  run the test, watch it fail, put the code back. A test that can't fail proves nothing.
- **Before each commit.** `./test.sh hooks` points git at `.githooks/`, whose
  pre-commit runs `./test.sh all` and refuses the commit if it fails
  (`git commit --no-verify` skips it once). It tests the working tree, not just
  what's staged. **A commit that touches nothing the shell tests test** (the box scripts
  under `appliances/`, the fakes in `tests/openwrt/`, `tests/conftest.py`, `wgt/wrt/`, the
  shell tests and their goldens: the hook's `shell_touched`) runs `./test.sh quick` instead,
  the suite without the tests marked `shell` (`tests/conftest.py`'s `SHELL_TESTS`). **A docs-only commit** (every staged path a `*.md` outside `wgt/` and
  `tests/`, which hold `.md` the code reads, a `LICENSE*`, or under `docs/`) runs only
  `git diff --cached --check`; anything else, or anything it can't classify, runs the full
  suite; `WGT_HOOK_FULL=1` always does.
- **In parallel.** `./test.sh all` runs the suite as several pytest processes at once, each
  taking every n-th test (`WGT_SHARD=<k>/<n>`, in `tests/conftest.py`) with its own
  `--basetemp`, and sums them into one `N passed` line: about 4 minutes instead of 11 on
  8 CPUs, the shell tests being most of it. `WGT_JOBS=1` runs one process.
- CI (`.github/workflows/tests.yml`) runs `./test.sh all` on every push and pull request,
  docs-only ones too, on Python 3.8 and 3.12: the hook's quick path never skips CI.
