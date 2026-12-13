"""wgt-ctl's local parts: the local-file comment, the server list, staged
jumps and the first-word grammar."""

from __future__ import annotations

import io
import os
import shutil
import subprocess

import pytest

from wgt import ctl, ui
from wgt.ctl import fleet, fleet_cmds, home, jumpfiles, newserver, rebuild, remote, tunnels
from wgt.errors import WgtError


def test_local_file_comment_replaces_old_one():
    text = "# local file: old.conf\n[Interface]\nPrivateKey = K\n"
    out = jumpfiles.with_local_file_comment(text, "paris.france.conf")
    assert out == "# local file: paris.france.conf\n[Interface]\nPrivateKey = K\n"
    assert jumpfiles.with_local_file_comment(out, "paris.france.conf") == out


def listing(local, text):
    """The server list as login files: one 'name user@host [/dir]' line each."""
    top = local / "wg-tunnels" / "fleet" / "servers"
    for login in top.glob("*/login"):
        login.unlink()
    for line in text.splitlines():
        name, *login = line.split()
        (top / name).mkdir(parents=True, exist_ok=True)
        (top / name / "login").write_text(" ".join(login) + "\n")


def devices_file(local):
    path = local / "wg-tunnels" / "fleet" / "device-list.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def set_devices(local, *lines):
    """fleet/device-list.json from "device number [removed date]" lines."""
    entries = {}
    for line in lines:
        name, number, *rest = line.split()
        entries[name] = fleet.Entry(int(number), rest[1] if rest else "")
    devices_file(local).write_text(fleet.format_entries(entries))


def devices_lines(local):
    """fleet/device-list.json read back as "device number [removed date]" lines."""
    return [f"{d} {e.number}" + (f" removed {e.removed}" if e.removed else "")
            for d, e in fleet.parse(devices_file(local).read_text()).items()]


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    listing(tmp_path, "dengar  root@1.2.3.4\nboba root@5.6.7.8 /srv/wgt")
    top = tmp_path / "wg-tunnels" / "fleet" / "servers"
    (top / "boba" / "login").write_text("# a comment\nroot@5.6.7.8 /srv/wgt\n")
    (top / "nordonly").mkdir()   # a folder with no login (a removed server's backups): not listed
    carriers = top / "boba" / "carriers"
    carriers.mkdir(parents=True)
    (carriers / "paris.france.conf").write_text("# jump: par-fr Proton Paris, France\n[Interface]\nPrivateKey = K\n")
    (carriers / "unnamed.conf").write_text("[Interface]\nPrivateKey = K2\n")
    return tmp_path


def test_servers_and_find(local):
    assert [(s.name, s.target, s.dir) for s in remote.servers()] == [
        ("boba", "root@5.6.7.8", "/srv/wgt"), ("dengar", "root@1.2.3.4", remote.DEF_DIR)]
    assert remote.find("1").name == "boba"
    with pytest.raises(WgtError):
        remote.find("nope")


def test_link_of_reads_the_jump_line(local):
    carriers = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers"
    assert home.carriers_dir("boba") == str(carriers)
    link = jumpfiles.link_of(str(carriers / "paris.france.conf"))
    assert link == ("par-fr", "Proton", "Paris, France") and link.label == "Paris, France (Proton)"
    assert jumpfiles.link_of(str(carriers / "unnamed.conf")) is None


@pytest.mark.parametrize("line", ["# jump: chi-us Chicago, IL", "# jump: lon-gb London",
                                  "# jump: nyc-us New York (Nord us12)", "# jump: anc-us Anchorage, AK (Nord)"])
def test_a_jump_line_from_before_providers_is_refused_naming_the_file(tmp_path, line):
    """An earlier "# jump: <code> <label>" line, where it can be told: never misread (a
    provider "New", place "York (Nord us12)"), nor taken for a file not named yet."""
    path = tmp_path / "old.conf"
    path.write_text(f"{line}\n[Interface]\n")
    with pytest.raises(WgtError, match="old.conf: its '# jump:' line is from before providers"):
        jumpfiles.link_of(str(path))
    assert jumpfiles.code_of(str(path)) == line.split()[2]      # its code still counts as taken


def test_a_staged_file_with_an_earlier_line_is_listed_not_a_stop(local, capsys):
    carriers = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers"
    (carriers / "london.conf").write_text("# jump: lon-gb London\n[Interface]\n")
    jumpfiles.print_exit_files(sorted(str(f) for f in carriers.iterdir()), ["lon-gb"])
    shown = capsys.readouterr().out
    assert "lon-gb" in shown and "(# jump: line from before providers)" in shown and "par-fr" in shown


def test_jump_line_replaces_old_one():
    text = "# jump: old - Old\n[Interface]\nPrivateKey = K\n"
    out = jumpfiles.with_jump_line(text, jumpfiles.Link("par-fr", "Proton", "Paris, France"))
    assert out == "# jump: par-fr Proton Paris, France\n[Interface]\nPrivateKey = K\n"
    assert jumpfiles.with_jump_line(out, jumpfiles.Link("par-fr", "Proton", "Paris, France")) == out


def test_naming_a_jump_writes_it_into_the_file_and_refuses_a_taken_code(local, monkeypatch):
    path = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers" / "unnamed.conf"
    replies = iter(["Paris, France", "Pro ton", "Proton", "par-fr", "par"])   # one word: asked again
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda prompt, gone="": next(replies))
    assert jumpfiles.make_link("boba", str(path)) == ("par", "Proton", "Paris, France")
    assert path.read_text() == "# jump: par Proton Paris, France\n[Interface]\nPrivateKey = K2\n"
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_naming_a_jump_refuses_a_code_the_server_already_has(local, monkeypatch):
    # the push runs `wgt jump add <code> --yes`, which would replace that jump
    path = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers" / "unnamed.conf"
    replies = iter(["Paris, France", "", "", "pa2"])   # no provider; the default "par" is on the server
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda prompt, gone="": next(replies))
    assert jumpfiles.make_link("boba", str(path), ["par"]) == ("pa2", "-", "Paris, France")


def test_naming_a_proton_file_takes_its_provider_and_country_without_asking(local, monkeypatch):
    path = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers" / "unnamed.conf"
    path.write_text("[Interface]\nPrivateKey = K2\n[Peer]\n# FR#252\nPublicKey = P\n")
    asked = []
    replies = iter(["Paris, France", ""])
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda prompt, gone="": asked.append(prompt) or next(replies))
    # dengar: none of its staged files is par-fr already (boba's paris.france.conf is)
    assert jumpfiles.make_link("dengar", str(path)) == ("par-fr", "Proton", "Paris, France")
    assert "(FR#252, Proton)" in asked[0] and len(asked) == 2


def test_naming_a_jump_stops_at_end_of_input_instead_of_asking_forever(local, monkeypatch):
    path = local / "wg-tunnels" / "fleet" / "servers" / "boba" / "carriers" / "unnamed.conf"
    replies = iter(["Paris, France", "", "par-fr"])   # no provider; par-fr is taken by paris.france.conf
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda prompt, gone="": next(replies, gone))
    with pytest.raises(WgtError, match="no code given"):
        jumpfiles.make_link("boba", str(path))
    assert path.read_text() == "[Interface]\nPrivateKey = K2\n"


def test_record_writes_a_login_and_forget_removes_it(local, monkeypatch):
    newserver.record("lando", "root@9.9.9.9", "/srv/x")
    login = local / "wg-tunnels" / "fleet" / "servers" / "lando" / "login"
    assert login.read_text() == "root@9.9.9.9 /srv/x\n" and oct(login.stat().st_mode & 0o777) == "0o600"
    assert [s.name for s in remote.servers()] == ["boba", "dengar", "lando"]
    remote.set_target(remote.find("lando"), "root@8.8.8.8")
    assert login.read_text() == "root@8.8.8.8 /srv/x\n"
    from wgt.ctl import rebuild
    rebuild.do_forget(remote.find("lando"), ["--yes"])
    assert [s.name for s in remote.servers()] == ["boba", "dengar"]
    assert (local / "wg-tunnels" / "fleet" / "servers" / "lando" / "carriers").is_dir()   # its jump files stay


def test_reserved_names():
    assert not remote.valid_server("all") and not remote.valid_server("init") and remote.valid_server("boba")


def test_all_refuses_single_server_commands(local):
    with pytest.raises(WgtError, match="takes one server"):
        ctl.on("all", "ssh", [])


@pytest.mark.parametrize("line", ["onlyname", "2bad root@h", "ok -oProxyCommand=x", "ok root@h relative/dir",
                                  "all root@h", "ok # only a comment"])
def test_bad_server_lines_refused(local, line):
    listing(local, line)
    with pytest.raises(WgtError, match="want"):
        remote.servers()


def test_dispatch(local, monkeypatch):
    seen = []
    monkeypatch.setattr(remote, "do_wgt", lambda s, args: seen.append((s.name, args)) or 0)
    assert ctl.main(["boba", "status"]) == 0
    assert ctl.main(["1", "client", "list"]) == 0
    assert seen == [("boba", ["status"]), ("boba", ["client", "list"])]
    assert ctl.main(["bobaa", "status"]) == 1          # a typo is not a command
    assert ctl.main(["boba", "frobnicate"]) == 1
    assert ctl.main(["boba", "pull", "--dry-run"]) == 1   # ctl commands take no stray arguments


def test_all_keeps_going(local, monkeypatch):
    def fake(s, args):
        if s.name == "dengar":
            raise WgtError("boom")
        return 0
    monkeypatch.setattr(remote, "do_wgt", fake)
    assert ctl.on("all", "test", []) == 1


def test_all_log_does_not_follow(local, monkeypatch):
    seen = []
    monkeypatch.setattr(remote, "do_wgt", lambda s, args: seen.append(args) or 0)
    ctl.on("all", "log", [])
    assert all("--no-follow" in a for a in seen)



def test_remove_tears_down_then_forgets(local, monkeypatch):
    sent = []
    monkeypatch.setattr(remote, "ssh", lambda target, cmd, **kw: (sent.append((target, cmd)), (0, ""))[1])
    assert rebuild.do_remove(remote.find("boba"), ["--yes"]) == 0
    target, cmd = sent[0]
    assert target == "root@5.6.7.8"
    assert cmd.index("rollback --purge --yes") < cmd.index("rm -rf /srv/wgt")   # rollback first
    assert "set -e" in cmd                                                       # a failed rollback deletes nothing
    assert [s.name for s in remote.servers()] == ["dengar"]


def test_remove_keeps_local_backups_and_unlists_the_server(local, monkeypatch):
    top = local / "wg-tunnels" / "fleet" / "servers" / "dengar"
    (top / "backups").mkdir(parents=True)
    (top / "backups" / "wireguard-tools.dengar.x.tar.gz").write_text("keys")
    monkeypatch.setattr(remote, "ssh", lambda target, cmd, **kw: (0, ""))
    assert rebuild.do_remove(remote.find("dengar"), ["--yes"]) == 0
    assert (top / "backups" / "wireguard-tools.dengar.x.tar.gz").exists() and not (top / "login").exists()
    assert [s.name for s in remote.servers()] == ["boba"]


def test_fetch_backup_lands_in_the_servers_backups(local, monkeypatch):
    monkeypatch.setattr(remote, "ssh", lambda target, cmd, **kw: (0, "/var/backups/wireguard-tools/a.tar.gz\n"))
    def scp(src, dest):
        with open(os.path.join(dest, "a.tar.gz"), "w") as f:
            f.write("x")
        return True
    monkeypatch.setattr(remote, "scp", scp)
    path = rebuild.fetch_backup(remote.find("dengar"))
    backups = local / "wg-tunnels" / "fleet" / "servers" / "dengar" / "backups"
    assert path == str(backups / "a.tar.gz") and oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert oct(backups.stat().st_mode & 0o777) == "0o700"


def test_a_folder_without_a_login_is_not_listed(local):
    assert "nordonly" not in [s.name for s in remote.servers()]


def test_init_refuses_a_name_whose_folder_differs_in_case(local):
    with pytest.raises(WgtError, match="name the server 'nordonly'"):
        newserver._refuse_listed("NordOnly")
    with pytest.raises(WgtError, match="already listed .as 'boba'"):
        newserver._refuse_listed("Boba")


def test_remove_failure_keeps_the_server_listed(local, monkeypatch):
    monkeypatch.setattr(remote, "ssh", lambda target, cmd, **kw: (1, ""))
    with pytest.raises(WgtError, match="stays listed"):
        rebuild.do_remove(remote.find("boba"), ["--yes"])
    assert [s.name for s in remote.servers()] == ["boba", "dengar"]


def test_remove_refuses_a_checkout_near_root(local):
    with pytest.raises(WgtError, match="too close to /"):
        rebuild.do_remove(remote.Server("x", "root@9.9.9.9", "/opt"), ["--yes"])


def test_client_name_skips_flag_values():
    assert fleet_cmds.client_name(["add", "--warp", "off", "par-fr.mac"]) == "par-fr.mac"
    assert fleet_cmds.client_name(["add", "mac", "--warp", "off"]) == "mac"
    assert fleet_cmds.client_name(["add", "--allowed-ips", "10.0.0.0/8", "--yes"]) == ""


def test_parse_move():
    opts, setup, sure = rebuild.parse_move(["--to", "9.9.9.9", "--yes", "--", "--endpoint", "vpn.example.com"])
    assert opts["--to"] == "9.9.9.9" and sure and setup == ["--endpoint", "vpn.example.com"]
    assert rebuild.parse_move([]) == ({"--to": "", "--user": "", "--branch": "main"}, [], False)
    with pytest.raises(WgtError):
        rebuild.parse_move(["--bogus"])


def test_set_target_keeps_checkout(local):
    remote.set_target(remote.find("boba"), "root@9.9.9.9")
    assert [(s.name, s.target, s.dir) for s in remote.servers()] == [
        ("boba", "root@9.9.9.9", "/srv/wgt"), ("dengar", "root@1.2.3.4", remote.DEF_DIR)]


@pytest.fixture
def mover(local, monkeypatch):
    """do_move with nothing remote: ssh/scp recorded; <fail> names a step whose ssh fails."""
    calls = []
    state = {"fail": ""}

    def fake_ssh(target, command, **kw):
        calls.append((target, command))
        return (1 if state["fail"] and state["fail"] in command else 0), ""
    monkeypatch.setattr(remote, "ssh", fake_ssh)
    monkeypatch.setattr(remote, "scp", lambda src, dest: calls.append(("scp", dest)) or True)
    monkeypatch.setattr(rebuild, "fetch_backup", lambda s: "/tmp/wireguard-tools.dengar.x.tar.gz")
    monkeypatch.setattr(newserver, "login", lambda t: None)
    monkeypatch.setattr(newserver, "probe", lambda t, a: {})
    monkeypatch.setattr(newserver, "install_checkout", lambda t, b: calls.append((t, "install")))
    monkeypatch.setattr(rebuild, "teardown", lambda t, d: calls.append((t, "teardown")) or 0)
    monkeypatch.setattr(remote, "repo_url", lambda: "https://example.invalid/wgt")
    monkeypatch.setattr(ui, "have_tty", lambda: False)
    return calls, state


def test_move_to_new_machine(mover):
    calls, _ = mover
    s = remote.find("dengar")
    assert rebuild.do_move(s, ["--to", "9.9.9.9", "--yes", "--", "--endpoint", "vpn.example.com"]) == 0
    steps = [(t, c.split(";")[0]) for t, c in calls]
    assert steps.index(("root@9.9.9.9", "install")) < steps.index(("root@1.2.3.4", f"{s.wgt} rollback --yes"))
    restore = next(c for t, c in calls if "restore" in c)
    assert "--endpoint vpn.example.com" in restore
    # its configs, rewritten by the restore, are delivered from the new machine
    fetched = next(i for i, (t, c) in enumerate(calls) if t == "root@9.9.9.9" and "SERVER_NAME" in c)
    assert fetched == len(calls) - 1                                     # delivery, last
    # --yes never tears the old machine down: only a person at a terminal decides that
    assert ("root@1.2.3.4", "teardown") not in calls
    assert remote.find("dengar").target == "root@9.9.9.9"


def test_move_interrupted_while_delivering_already_lists_the_new_machine(mover, monkeypatch):
    # the old machine is down by then: a Ctrl-C in the delivery mustn't leave the list on it
    def interrupted(s):
        raise KeyboardInterrupt
    monkeypatch.setattr(tunnels, "deliver", interrupted)
    with pytest.raises(KeyboardInterrupt):
        rebuild.do_move(remote.find("dengar"), ["--to", "9.9.9.9", "--yes"])
    assert remote.find("dengar").target == "root@9.9.9.9"
    assert ("root@1.2.3.4", "teardown") not in mover[0]   # left down but intact (--yes doesn't tear it down)


def test_move_failed_restore_keeps_list(mover):
    calls, state = mover
    state["fail"] = "restore"
    assert rebuild.do_move(remote.find("dengar"), ["--to", "9.9.9.9", "--yes"]) == 1
    assert remote.find("dengar").target == "root@1.2.3.4"        # still the old machine
    assert not any(c == "teardown" for _, c in calls)


def test_move_in_place_purges_and_reclones(mover):
    calls, _ = mover
    s = remote.find("dengar")
    assert rebuild.do_move(s, ["--yes"]) == 0
    cmds = [c for _, c in calls]
    assert f"{s.wgt} rollback --purge --yes" in cmds and "install" in cmds
    assert not any(c == "teardown" for c in cmds)


def test_move_needs_default_checkout(mover):
    with pytest.raises(WgtError):
        rebuild.do_move(remote.find("boba"), ["--yes"])


# --- static device numbers across the fleet ---

def answers_from(monkeypatch, held, calls=None):
    """The servers answer `device list --tsv` from <held> (server -> device ->
    number); a server not in it doesn't answer. `device set/rename` go to <calls>."""
    def fake_ssh(target, cmd, **kw):
        name = {"root@1.2.3.4": "dengar", "root@5.6.7.8": "boba"}[target]
        if name not in held:
            return 1, ""
        return 0, "".join(f"{d}\t{'' if n is None else n}\n" for d, n in held[name].items())
    monkeypatch.setattr(remote, "ssh", fake_ssh)
    seen = [] if calls is None else calls
    monkeypatch.setattr(remote, "do_wgt", lambda s, args: seen.append((s.name, args)) or 0)
    return seen


def test_clients_table_has_server_device_config(local, monkeypatch, capsys):
    row = "warp.par-fr.mbp-1\tpar-fr\t10.0.0.5\tnever\t0/0\t0.0.0.0/0\tjump:Paris\t10.9.8.4\n"
    monkeypatch.setattr(remote, "ssh", lambda target, cmd, **kw: (0, row if target == "root@1.2.3.4" else ""))
    fleet_cmds.cmd_clients()
    lines = capsys.readouterr().out.splitlines()
    head = next(line for line in lines if "SERVER" in line)
    assert head.split()[:3] == ["SERVER", "DEVICE", "CONFIG"]
    assert next(line for line in lines if "dengar" in line).split()[:3] == ["dengar", "mbp-1", "warp.par-fr.mbp-1"]


def test_add_takes_the_next_low_number_and_remembers_it(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"mac": 2}, "boba": {"mac": 2}})
    assert ctl.on("boba", "client", ["add", "phone", "--yes"]) == 0
    assert calls == [("boba", ["client", "add", "phone", "--yes", "--device-number", "3"])]
    assert devices_lines(local) == ["mac 2", "phone 3"]


def test_a_dry_run_add_doesnt_use_up_a_number(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"mac": 2}, "boba": {"mac": 2}})
    assert ctl.on("boba", "client", ["add", "phone", "--dry-run"]) == 0
    assert calls[0][1][-2:] == ["--device-number", "3"]
    assert "phone" not in devices_file(local).read_text()


def test_add_reuses_the_number_the_fleet_has_for_the_device(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"mac": 2, "phone": 5}, "boba": {"mac": 2}})
    ctl.on("boba", "client", ["add", "warp.phone", "--yes"])
    assert calls[0][1][-2:] == ["--device-number", "5"]


def test_add_uses_local_devices_for_a_server_that_is_down(local, monkeypatch):
    set_devices(local, "phone 9")
    calls = answers_from(monkeypatch, {"boba": {}})
    ctl.on("boba", "client", ["add", "phone", "--yes"])
    assert calls[0][1][-2:] == ["--device-number", "9"]
    assert "removed" not in devices_file(local).read_text()   # dengar might still have it


def test_add_numbers_a_device_even_if_the_sweep_missed_the_server(local, monkeypatch):
    """A blip while reading must not leave it to take a number outside the fleet's."""
    calls = answers_from(monkeypatch, {"dengar": {}})
    ctl.on("boba", "client", ["add", "phone", "--yes"])
    assert calls[0][1][-2:] == ["--device-number", "2"]


def test_add_all_gives_each_server_the_same_number(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {}})
    assert ctl.on("all", "client", ["add", "phone", "--yes"]) == 0
    assert [c[1] for c in calls] == [["client", "add", "phone", "--yes", "--device-number", "2"]] * 2


def test_a_failed_add_gives_its_new_number_back(local, monkeypatch):
    answers_from(monkeypatch, {"dengar": {}, "boba": {}})
    monkeypatch.setattr(remote, "do_wgt", lambda s, words: 1)
    assert ctl.on("boba", "client", ["add", "phone", "--yes"]) == 1
    assert "phone" not in fleet_cmds.read_entries()
    assert ctl.on("all", "client", ["add", "phone", "--yes"]) == 1
    assert "phone" not in fleet_cmds.read_entries()


def test_a_failed_add_keeps_a_number_already_in_use(local, monkeypatch):
    set_devices(local, "phone 7")
    answers_from(monkeypatch, {"dengar": {}, "boba": {}})
    monkeypatch.setattr(remote, "do_wgt", lambda s, words: 1)
    ctl.on("boba", "client", ["add", "phone", "--yes"])
    assert fleet_cmds.read_entries()["phone"].number == 7


@pytest.mark.parametrize("cmd", ["client", "device"])
def test_all_rename_is_the_whole_device_either_way(local, monkeypatch, cmd):
    calls = answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {"phone": 5}})
    set_devices(local, "phone 5")
    assert ctl.on("all", cmd, ["rename", "phone", "pixel", "--yes"]) == 0
    assert [c[1] for c in calls] == [["device", "rename", "phone", "pixel", "--yes"]] * 2
    assert fleet_cmds.read_entries()["pixel"].number == 5


def test_all_rename_refuses_to_merge_two_devices(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {"pixel": 6}})
    with pytest.raises(WgtError, match="another device"):
        ctl.on("all", "device", ["rename", "phone", "pixel"])
    assert not calls


def test_all_rename_dry_run_keeps_the_local_record(local, monkeypatch):
    answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {"phone": 5}})
    set_devices(local, "phone 5")
    ctl.on("all", "device", ["rename", "phone", "pixel", "--dry-run"])
    assert "phone" in fleet_cmds.read_entries()


def test_add_keeps_a_number_given_by_hand(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {}, "boba": {}})
    ctl.on("boba", "client", ["add", "phone", "--device-number", "40"])
    assert calls[0][1] == ["client", "add", "phone", "--device-number", "40"]


def test_a_removed_device_is_flagged_and_its_number_not_reused(local, monkeypatch):
    set_devices(local, "old 7")
    calls = answers_from(monkeypatch, {"dengar": {}, "boba": {}})
    ctl.on("boba", "client", ["add", "phone", "--yes"])
    assert calls[0][1][-1] == "8"
    assert devices_lines(local)[0].startswith("old 7 removed ")


def test_devices_sync_gives_one_number_on_every_server(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"mac": None}, "boba": {"mac": None}})
    assert ctl.main(["devices", "sync"]) == 0
    assert calls == [("boba", ["device", "set", "mac", "2"]), ("dengar", ["device", "set", "mac", "2"])]


def test_devices_fix_sets_every_holder_and_refuses_a_taken_number(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"mac": 2, "tv": 3}, "boba": {"mac": 200}})
    assert ctl.main(["devices", "fix", "mac", "3"]) == 1    # tv's
    assert calls == []
    assert ctl.main(["devices", "fix", "mac", "9"]) == 0
    assert calls == [("boba", ["device", "set", "mac", "9"]), ("dengar", ["device", "set", "mac", "9"])]
    assert "mac 9" in devices_lines(local)


def test_devices_forget_refuses_while_a_server_might_have_it(local, monkeypatch):
    set_devices(local, "old 7 removed 2026-01-01")
    answers_from(monkeypatch, {"boba": {}})
    assert ctl.main(["devices", "forget", "old"]) == 1      # dengar didn't answer
    answers_from(monkeypatch, {"dengar": {"old": 7}, "boba": {}})
    assert ctl.main(["devices", "forget", "old"]) == 1      # still on dengar
    answers_from(monkeypatch, {"dengar": {}, "boba": {}})
    assert ctl.main(["devices", "forget", "old"]) == 0
    assert "old" not in devices_file(local).read_text()


def test_rename_everywhere(local, monkeypatch):
    set_devices(local, "phone 5")
    calls = answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {"mac": 2}})
    assert ctl.on("all", "client", ["rename", "phone", "pixel"]) == 0
    assert calls == [("dengar", ["device", "rename", "phone", "pixel"])]   # only where it is
    assert devices_lines(local) == ["pixel 5"]


def test_rename_everywhere_keeps_a_removed_devices_number_taken(local, monkeypatch):
    """Renaming onto a removed device's name: its number must not be handed out again."""
    set_devices(local, "phone 5", "pixel 9 removed 2026-01-01")
    answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {}})
    assert ctl.on("all", "client", ["rename", "phone", "pixel"]) == 0
    lines = devices_lines(local)
    assert "pixel 5" in lines and "pixel.removed 9 removed 2026-01-01" in lines


def test_rename_everywhere_refuses_config_names_clashes_and_a_missing_server(local, monkeypatch):
    calls = answers_from(monkeypatch, {"dengar": {"phone": 5, "pixel": 6}, "boba": {}})
    with pytest.raises(WgtError, match="device names"):
        ctl.on("all", "client", ["rename", "warp.phone", "warp.pixel"])
    with pytest.raises(WgtError, match="already exists"):
        ctl.on("all", "client", ["rename", "phone", "pixel"])
    answers_from(monkeypatch, {"boba": {"phone": 5}}, calls)
    with pytest.raises(WgtError, match="nothing renamed"):
        ctl.on("all", "client", ["rename", "phone", "pixel"])
    assert calls == []


def test_rename_everywhere_force_can_be_finished_later(local, monkeypatch):
    set_devices(local, "phone 5")
    calls = answers_from(monkeypatch, {"boba": {"phone": 5}})
    assert ctl.on("all", "client", ["rename", "phone", "pixel", "--force"]) == 0
    calls.clear()
    answers_from(monkeypatch, {"dengar": {"phone": 5}, "boba": {"pixel": 5}}, calls)
    assert ctl.on("all", "client", ["rename", "phone", "pixel"]) == 0
    assert calls == [("dengar", ["device", "rename", "phone", "pixel"])]
    assert devices_lines(local) == ["pixel 5"]


# --- first contact, in-place moves, init again ---

def test_first_login_gives_ssh_a_valid_command_line(monkeypatch):
    """Tests fake ssh everywhere else; this is the real argv, and real ssh parses it."""
    runs = []
    monkeypatch.setattr(remote, "can_login", lambda target: False)
    monkeypatch.setattr(ui, "yes", lambda *a, **k: False)
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **k: runs.append(args) or subprocess.CompletedProcess(args, 0))
    newserver.login("root@192.0.2.1")
    argv = runs[0]
    assert "StrictHostKeyChecking=ask" in argv and "StrictHostKeyChecking=yes" not in argv
    monkeypatch.undo()
    if shutil.which("ssh"):
        options = argv[1:-2]   # without ssh itself, the target and the command
        assert subprocess.run(["ssh", "-G", *options, "x.invalid"], capture_output=True).returncode == 0


def test_move_in_place_checks_the_branch_before_purging(mover):
    calls, state = mover
    state["fail"] = "ls-remote"
    with pytest.raises(WgtError, match="nothing has changed"):
        rebuild.do_move(remote.find("dengar"), ["--yes", "--branch", "typo"])
    assert not any("rollback" in c or "install" in c for _, c in calls)


def test_move_in_place_clone_failure_says_how_to_recover(mover, monkeypatch):
    def no_clone(target, branch):
        raise WgtError("clone failed")
    told = io.StringIO()
    monkeypatch.setattr(remote.out, "stream", told)
    monkeypatch.setattr(remote.out, "err", told)
    monkeypatch.setattr(newserver, "install_checkout", no_clone)
    assert rebuild.do_move(remote.find("dengar"), ["--yes"]) == 1
    assert f"{remote.DEF_DIR}/bin/wgt restore" in told.getvalue()


def test_move_failed_rollback_in_place_says_how_to_recover(mover, monkeypatch):
    _, state = mover
    state["fail"] = "rollback"
    told = io.StringIO()
    monkeypatch.setattr(remote.out, "stream", told)
    monkeypatch.setattr(remote.out, "err", told)
    assert rebuild.do_move(remote.find("dengar"), ["--yes"]) == 1
    assert f"{remote.DEF_DIR}/bin/wgt restore" in told.getvalue()


def test_move_enter_keeps_the_old_machine(mover, monkeypatch):
    calls, _ = mover
    monkeypatch.setattr(ui, "have_tty", lambda: True)
    monkeypatch.setattr(ui, "ask", lambda prompt, gone="": "dengar" if "Type" in prompt else "")
    assert rebuild.do_move(remote.find("dengar"), ["--to", "9.9.9.9"]) == 0
    assert not any(c == "teardown" for _, c in calls)


@pytest.fixture
def initing(local, monkeypatch):
    """cmd_init with nothing remote; <probe> is what the server says, <setup_rc> how setup ends."""
    state = {"probe": {}, "setup_rc": 0, "installed": False, "setups": 0, "delivered": []}

    def fake_ssh(target, command, **kw):
        state["setups"] += " setup " in command
        return state["setup_rc"], ""

    monkeypatch.setattr(newserver, "login", lambda target: None)
    monkeypatch.setattr(newserver, "probe", lambda target, address: state["probe"])
    monkeypatch.setattr(newserver, "install_checkout", lambda target, branch: state.update(installed=True))
    monkeypatch.setattr(newserver, "fleet_subnets", list)
    monkeypatch.setattr(remote, "ssh", fake_ssh)
    monkeypatch.setattr(tunnels, "deliver", lambda s: state["delivered"].append((s.name, s.target)))
    return state


INIT = ["--address", "9.9.9.9", "--name", "newbie"]


def test_init_adopts_a_finished_server(initing):
    initing["probe"] = {"finished": "1", "saved": "old", "checkout": "1"}
    newserver.cmd_init(INIT)
    assert remote.find("old").target == "root@9.9.9.9"
    assert not initing["installed"] and not initing["setups"]
    assert initing["delivered"] == [("old", "root@9.9.9.9")]   # its clients' copies


@pytest.mark.parametrize("probe", [{"saved": "newbie", "checkout": "1"}, {"checkout": "1"}])
def test_init_finishes_an_unfinished_setup(initing, probe):
    initing["probe"] = probe
    newserver.cmd_init(INIT)
    assert initing["installed"] and initing["setups"] == 1
    assert remote.find("newbie").target == "root@9.9.9.9"
    assert initing["delivered"] == [("newbie", "root@9.9.9.9")]   # a re-run may have kept clients


def test_init_refuses_a_listed_name_in_another_case(initing):
    # on a Mac's file system Dengar's folders and copies would be dengar's
    with pytest.raises(WgtError, match="as 'dengar'"):
        newserver.cmd_init(["--address", "9.9.9.9", "--name", "Dengar"])
    assert not initing["setups"]


def test_init_failed_setup_stays_off_the_list(initing):
    initing["setup_rc"] = 1
    with pytest.raises(WgtError, match="re-run"):
        newserver.cmd_init(INIT)
    assert all(s.name != "newbie" for s in remote.servers())
    assert initing["delivered"] == []


def test_init_with_a_dry_run_setup_stays_off_the_list(initing):
    # nothing was set up: listed, the name would refuse the real init
    newserver.cmd_init(INIT + ["--", "--dry-run"])
    assert initing["setups"] == 1
    assert all(s.name != "newbie" for s in remote.servers())
    assert initing["delivered"] == []


def test_ssh_passes_a_command_as_the_user_wrote_it(local, monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **k: seen.append(args) or subprocess.CompletedProcess(args, 0))
    ctl.do_ssh(remote.find("dengar"), ["ls -la | head"])
    assert seen[0][-1] == "ls -la | head"


@pytest.mark.parametrize("name", ["status", "pull", "move", "client"])
def test_a_server_cant_be_named_after_a_command(name):
    assert not remote.valid_server(name)


def test_every_wgt_command_can_be_reached_from_ctl():
    from wgt import cli
    # gateway: tpk-ctl's, with its settings on stdin, not a command for a server word
    assert set(remote.WGT_COMMANDS) == set(cli.COMMANDS) - {"watchdog", "debug", "gateway"}


def test_the_reserved_command_names_match_the_commands():
    assert set(remote.CTL_COMMANDS) == set(ctl.CTL)


def test_the_scripts_sent_to_servers_are_valid_bash(local, monkeypatch):
    """ssh is faked everywhere, so nothing else would notice a broken one."""
    if not shutil.which("bash"):
        pytest.skip("no bash")
    sent = []
    monkeypatch.setattr(remote, "ssh",
                        lambda target, command, **k: sent.append(command) or (0, "uid=0\nos=debian 12\n"))
    monkeypatch.setattr(remote, "repo_url", lambda: "https://example.invalid/wgt")
    newserver.probe("root@h", "h")
    newserver.install_checkout("root@h", "main")
    rebuild.teardown("root@h", remote.DEF_DIR)
    newserver.require_branch("root@h", "main")
    assert len(sent) == 4
    for script in sent:
        checked = subprocess.run(["bash", "-n", "-c", script], capture_output=True, text=True)
        assert checked.returncode == 0, checked.stderr + script


def test_an_unreachable_server_isnt_one_with_no_jumps(monkeypatch):
    from wgt.ctl import jumpfiles, remote
    from wgt.errors import WgtError
    monkeypatch.setattr(remote, "ssh", lambda *a, **k: (255, ""))
    with pytest.raises(WgtError, match="can't reach"):
        jumpfiles.remote_exit_codes(remote.Server("boba", "root@boba"))


def test_init_reads_the_state_file_as_wgt_does(monkeypatch):
    """The last line for a key wins, and a key is whole: not WARP_MTU for WARP."""
    state = "uid=0\nos=debian 12\ncheckout=1\nSERVER_NAME=old\nWARP_MTU=1280\nSERVER_NAME=boba\nSETUP_DONE=1\n"
    monkeypatch.setattr(remote, "ssh", lambda target, command, **k: (0, state))
    assert newserver.probe("root@h", "h") == {"uid": "0", "os": "debian 12", "checkout": "1",
                                              "finished": "1", "saved": "boba", "number": "none"}
    monkeypatch.setattr(remote, "ssh", lambda target, command, **k: (0, state.replace("SETUP_DONE=1\n", "")))
    assert "finished" not in newserver.probe("root@h", "h")


def test_fleet_subnets_read_each_servers_state(local, monkeypatch):
    answers = {"root@1.2.3.4": (0, "WG_SUBNET=10.1.1.0/24\nWG_SUBNET=10.2.2.0/24\n"), "root@5.6.7.8": (255, "")}
    monkeypatch.setattr(remote, "ssh", lambda target, command, **k: answers[target])
    assert newserver.fleet_subnets() == ["10.2.2.0/24"]


def test_list_shows_staged_jumps_by_name(local, monkeypatch, capsys):
    carriers = local / "wg-tunnels" / "fleet" / "servers" / "dengar" / "carriers"
    carriers.mkdir(parents=True)
    for name in ("a.conf", "a-b.conf", "notes.txt", "a.conf.20261112-120000.bak"):
        (carriers / name).write_text("")
    remote.cmd_list(quick=True)
    assert "jump files staged: a,a-b" in capsys.readouterr().out


@pytest.mark.parametrize("banner", ["Welcome\n", "Welcome", ""])
def test_a_login_banner_never_reaches_a_captured_read(monkeypatch, banner):
    # root's shell startup files may print before the command runs, with or without a newline
    real = subprocess.run

    def remote_side(args, **k):
        return real(["bash", "-c", f"printf %s {banner!r}; " + args[-1]], capture_output=True)
    monkeypatch.setattr(remote.subprocess, "run", remote_side)
    assert remote.ssh("root@h", "echo SERVER_NAME=x; echo dev", capture=True) == (0, "SERVER_NAME=x\ndev\n")


@pytest.mark.parametrize("source,tty,answer,replaced", [
    ("paris.conf", False, None, True),           # this file again: an update, nothing asked
    ("proton-fr.conf", True, True, True),        # another file: asked, yes
    ("proton-fr.conf", True, False, False),      # asked, no: kept
    ("proton-fr.conf", False, None, False),      # no terminal to ask on: refused
    ("", True, True, True),                      # added on the server: asked too
])
def test_pushing_a_named_file_over_another_files_jump_asks_first(monkeypatch, source, tty, answer, replaced):
    def ssh(target, command, **k):
        if "exits.db" in command:
            return 0, "par-fr 1 Paris\n"
        return 0, source + "\n"
    asked = []
    monkeypatch.setattr(remote, "ssh", ssh)
    monkeypatch.setattr(ui, "have_tty", lambda: tty)
    monkeypatch.setattr(ui, "yes", lambda q, default: asked.append(q) or answer)
    s = remote.Server("boba", "root@h")
    if replaced:
        jumpfiles.confirm_replace(s, "par-fr", "paris.conf")
    else:
        with pytest.raises(WgtError):
            jumpfiles.confirm_replace(s, "par-fr", "paris.conf")
    assert bool(asked) == (answer is not None)
    jumpfiles.confirm_replace(s, "nyc-us", "paris.conf")   # a code the server doesn't have: nothing to ask


def test_adopt_records_the_checkout_its_wgt_link_names(initing):
    initing["probe"] = {"finished": "1", "saved": "old", "link": "/srv/wgt/bin/wgt"}
    newserver.cmd_init(INIT)
    assert remote.find("old").dir == "/srv/wgt"
    assert newserver.adopted_checkout("") == newserver.adopted_checkout("/usr/bin/python3") == remote.DEF_DIR


def test_jump_add_refuses_leftover_words():
    with pytest.raises(WgtError, match="usage"):
        jumpfiles.do_exit_add(remote.Server("boba", "root@boba"), ["1", "2"])


def _puck(store, puck, gateway, server=None):
    d = store / "wg-tunnels" / "fleet" / "appliances" / puck / "puck"
    (d / "gateways").mkdir(parents=True, exist_ok=True)
    (d / "puck.conf").write_text('SSH_LAN="pi@home.local"\n')
    body = f'WGT_SERVER="{server}"      # the wgt-ctl server\n' if server else "# no WGT_SERVER\n"
    (d / "gateways" / f"{gateway}.conf").write_text(body)


def test_linked_pucks_by_wgt_server_or_gateway_name(local):
    """M4 (review 1795931347): the pucks a server's move leaves dark: a gateway file whose
    WGT_SERVER is it, or (none set) one named for it. Others aren't."""
    _puck(local, "home", "vps", server="dengar")
    _puck(local, "mom", "dengar")
    _puck(local, "cabin", "boba", server="boba")
    assert home.linked_pucks("dengar") == [("home", "vps"), ("mom", "dengar")]
    assert home.linked_pucks("ig88") == []


def _said(monkeypatch):
    """What remote.out prints, both streams in order (Out binds sys.stdout/err at import,
    so pytest's own capture doesn't see it)."""
    import io
    buf = io.StringIO()
    monkeypatch.setattr(remote.out, "stream", buf)
    monkeypatch.setattr(remote.out, "err", buf)
    return buf


def test_move_warns_about_linked_pucks_and_ends_with_their_relink(mover, local, monkeypatch):
    """M4: a move "succeeds" while a puck's exits stay dark until it's re-linked: the move says
    so before step 1, and ends with each puck's link-and-test line."""
    _puck(local, "home", "vps", server="dengar")
    buf = _said(monkeypatch)
    assert rebuild.do_move(remote.find("dengar"), ["--to", "9.9.9.9", "--yes"]) == 0
    text = buf.getvalue()
    assert text.index("dengar is a gateway for home.vps") < text.index("1. Backing up dengar")
    assert text.rindex("bin/tpk-ctl home.vps link && bin/tpk-ctl home.vps test") > text.index("5. Testing")


def test_a_move_with_no_linked_puck_says_nothing_about_pucks(mover, monkeypatch):
    buf = _said(monkeypatch)
    assert rebuild.do_move(remote.find("dengar"), ["--to", "9.9.9.9", "--yes"]) == 0
    assert "puck" not in buf.getvalue().lower()


def test_server_number_is_never_passed_through(local, monkeypatch):
    """`wgt-ctl all setup --server-number 5` would number every unnumbered server 5 at once,
    with nothing in the fleet file: refused before any server is reached, in every form."""
    reached = []
    monkeypatch.setattr(remote, "ssh", lambda *a, **kw: reached.append(a) or (0, ""))
    monkeypatch.setattr(remote, "do_wgt", lambda *a, **kw: reached.append(a) or 0)
    monkeypatch.setattr(remote, "pick", lambda: reached.append("pick"))
    for sel, cmd, args in (("all", "setup", ["--server-number", "5"]),
                           ("boba", "setup", ["--server-number", "5"]),
                           ("boba", "setup", ["--yes", "--server-number=5"]),
                           ("", "setup", ["--server-number", "5"]),
                           ("dengar", "move", ["--yes", "--", "--server-number", "5"])):
        with pytest.raises(WgtError, match="number"):
            ctl.on(sel, cmd, args)
    assert ctl.main(["all", "setup", "--server-number", "5"]) == 1
    assert reached == []
