"""What tpk-ctl is run through, one scenario each: its arguments, environment and
stdin, and how the store or the stand-ins' replies differ from the bench's.
Each is recorded once from the shell tpk-ctl (tests/golden/tpk/<name>.txt)."""

from __future__ import annotations

from .harness import gateway, settings

YES = {"TPK_YES": "1"}
PUCKLAN = {"JUMP_PUCKLAN": "yes", "JUMP_PUCKLAN_MAP": "192.168.101.0/24"}
DRY = {"TPK_DRY_RUN": "1"}


def _mom_on_boba(**extra):
    def setup(b):
        values = {"TPK_ROUTING": "wgt", "WGT_SERVER": "boba", "TPK_LINK": "10.99.0.12/30", "PUCK_PORT": "51830"}
        values.update(extra)
        b.put("mom/gateways/boba.conf", gateway(**values))
    return setup


def _boba(**extra):
    def setup(b):
        values = {"TPK_ROUTING": "wgt", "WGT_SERVER": "boba", "TPK_LINK": "10.99.0.4/30", "PUCK_PORT": "51822",
                  "JUMP_LABEL": "Home", "JUMP_LANONLY": "yes", "WG_IF": "wg0"}
        values.update(extra)
        b.put("home/gateways/boba.conf", gateway(**values))
    return setup


def _vps_linked(b):
    b.put("home/gateways/vps.conf", gateway(
        TPK_ROUTING="tpk", GATEWAY_SSH="root@vps.test", GATEWAY_HOST="vps.test", TPK_LINK="10.99.0.8/30",
        PUCK_PORT="51824", CLIENT_IPS="10.20.30.50 10.20.30.51", WG_IF="wg0"))


def _reply(kind, key, out, rc=0):
    def setup(b):
        b.replies[kind][key] = [out, rc]
    return setup


def _login(server, line):
    def setup(b):
        (b.store / "fleet" / "servers" / server / "login").write_text(line + "\n")
    return setup


def _probe(target, rc):
    def setup(b):
        b.replies["probe"][target] = rc
    return setup


def _ssh_lan(addr):
    def setup(b):
        b.put("home/puck.conf", settings(SSH_LAN=f"root@{addr}", SSH_CLOUDFLARE="", CF_TOKEN_FILE=""))
    return setup


def _both(*fns):
    def setup(b):
        for f in fns:
            f(b)
    return setup


def _drop(rel):
    def setup(b):
        name, rest = rel.split("/", 1)
        box = b.store / "fleet" / "appliances" / name
        (box / rest if rest == "wifi.conf" else box / "puck" / rest).unlink()
    return setup


def _cloudflare(b):
    b.put("home/puck.conf", settings(SSH_LAN="pi@home.local", SSH_CLOUDFLARE="ssh.home.test",
                                     CF_TOKEN_FILE=str(b.tmp / "cf-token")))
    (b.tmp / "cf-token").write_text("cf-secret-token\n")


def _pucknet_slot(b):
    (b.store / "fleet" / "pucknet.json").write_text(
        '{"secret": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "psk": 1, "slots": {"home": {"slot": 3}}}\n')


def _wifi(text):
    def setup(b):
        b.put("home/wifi.conf", text)
    return setup


def _ap(text):
    def setup(b):
        b.put("home/ap.conf", text)
    return setup


# name: (args, env, stdin, setup)
SCENARIOS = {
    "help": ([], {}, "", None),
    "help-flag": (["--help"], {}, "", None),
    "unknown-command": (["home", "bogus"], {}, "", None),
    "no-puck-named": (["config"], {}, "", None),
    "no-puck-named-default": (["config"], {"TPK_PUCK": "home"}, "", None),
    "no-such-puck": (["nobody", "config"], {}, "", None),
    "new": (["new", "kid"], {}, "", None),
    "new-wifi": (["new", "kid", "--wifi"], {}, "", None),
    "new-exists": (["new", "home"], {}, "", None),
    "new-bad-name": (["new", "Bad_Name"], {}, "", None),
    "new-command-word": (["new", "status"], {}, "", None),
    "new-no-name": (["new"], {}, "", None),
    "config": (["home", "config"], {}, "", None),
    "config-one": (["home.boba", "config"], {}, "", None),
    "config-no-gateways": (["mom", "config"], {}, "", None),
    "config-bad-link": (["home.boba", "config"], {}, "", _boba(TPK_LINK="10.99.0.5/30")),
    "config-bad-port": (["home.boba", "config"], {}, "", _boba(PUCK_PORT="51x")),
    "config-bad-jump-code": (["home.boba", "config"], {}, "", _boba(JUMP_CODE="all")),
    "config-clash-port": (["home.boba", "config"], {}, "", _mom_on_boba(PUCK_PORT="51822")),
    "config-clash-link": (["home.boba", "config"], {}, "", _mom_on_boba(TPK_LINK="10.99.0.4/30")),
    "config-clash-jump": (["home.boba", "config"], {}, "", _mom_on_boba(JUMP_CODE="home")),
    "config-no-clash": (["home.boba", "config"], {}, "", _mom_on_boba()),
    "config-routing-bad": (["home.boba", "config"], {}, "", _boba(TPK_ROUTING="other")),
    "config-placeholder": (["home.vps", "config"], {}, "", lambda b: b.put("home/gateways/vps.conf", gateway(
        TPK_ROUTING="tpk", GATEWAY_SSH="root@gateway.example.com", GATEWAY_HOST="gateway.example.com"))),
    "gateway-list": (["home", "gateway"], {}, "", None),
    "gateway-list-none": (["mom", "gateway", "list"], {}, "", None),
    "gateway-bad-sub": (["home", "gateway", "frob"], {}, "", None),
    "two-gateways-no-tty": (["home", "link"], {}, "", None),
    "two-gateways-default": (["home", "link"], {"TPK_GATEWAY": "boba", **YES}, "", None),
    "link-wgt": (["home.boba", "link"], YES, "", None),
    "link-pick": (["home.vps", "link"], YES, "", None),
    "link-pick-dry": (["home.vps", "link"], DRY, "", None),
    "link-no-confirm": (["home.vps", "link"], {}, "", None),
    # `wgt gateway` runs from the checkout the gateway's login line names (else /opt/wireguard-tools).
    "link-wgt-gateway-checkout": (["home.boba", "link"], YES, "",
                                  _login("boba", "root@boba.test /srv/wireguard-tools")),
    "link-no-pubkey": (["home.boba", "link"], YES, "", _reply("script", "puck.sh link", "")),
    "exit-wgt": (["home.boba", "exit"], YES, "", None),
    "exit-wgt-exists": (["home.boba", "exit"], YES, "", _both(
        _reply("script", "puck.sh jump main", "JUMP=exists\n"),
        _reply("script", "puck.sh jump lanonly", "JUMP=exists\nLAN=10.100.1.0/24\nPUCK_LAN=192.168.7.0/24\n"))),
    # Labelled already (place, then the puck provider): exit leaves the label alone, no wgt jump label.
    "exit-wgt-exists-labelled": (["home.boba", "exit"], YES, "", _both(
        _reply("script", "puck.sh jump main", "JUMP=exists\n"),
        _reply("script", "puck.sh jump lanonly", "JUMP=exists\nLAN=10.100.1.0/24\nPUCK_LAN=192.168.7.0/24\n"),
        _reply("wgt", "jump list", "home    Home (puck)     idle   0   10.99.0.6:51825\n"
                                   "home-l  Home, LAN only (puck) (routes 10.100.1.0/24)   up (1 active)   1"
                                   "   10.99.0.6:51827\n"))),
    "exit-wgt-exists-dry": (["home.boba", "exit"], DRY, "", _both(
        _reply("script", "puck.sh jump main", "JUMP=exists\n"),
        _reply("script", "puck.sh jump lanonly", "JUMP=exists\nLAN=10.100.1.0/24\nPUCK_LAN=192.168.7.0/24\n"))),
    # An older tunnel-puck routed the LAN itself: exit moves the routes to the map, test fails till then.
    "exit-wgt-old-lan-routes": (["home.boba", "exit"], YES, "", _both(
        _reply("script", "puck.sh jump main", "JUMP=exists\n"),
        _reply("script", "puck.sh jump lanonly", "JUMP=exists\nLAN=10.100.1.0/24\nPUCK_LAN=192.168.7.0/24\n"),
        _reply("wgt", "jump routes home-l", "192.168.3.0/24\n"))),
    "test-old-lan-routes": (["home.boba", "test"], {}, "", _reply("wgt", "jump routes home-l", "192.168.3.0/24\n")),
    # M1 (review 1795931347): wgt-ctl can't read the jump's routes (ssh down, say). exit stops
    # and never rewrites them on an answer it didn't get; test reports it as a FAIL and goes on.
    "exit-wgt-routes-unreadable": (["home.boba", "exit"], YES, "", _both(
        _reply("script", "puck.sh jump main", "JUMP=exists\n"),
        _reply("script", "puck.sh jump lanonly", "JUMP=exists\nLAN=10.100.1.0/24\nPUCK_LAN=192.168.7.0/24\n"),
        _reply("wgt", "jump routes home-l", "", 255))),
    "test-routes-unreadable": (["home.boba", "test"], {}, "", _reply("wgt", "jump routes home-l", "", 255)),
    # L1 (review 1795931347): status says when a gateway read failed, rather than an empty table.
    "status-gateway-unreadable": (["home.boba", "status"], {}, "", _both(
        _reply("wgt", "jump list", "", 255), _reply("wgt", "client list --tsv", "", 255))),
    "exit-wgt-taken": (["home.boba", "exit"], YES, "", _reply(
        "wgt", "jump list", "home    Someone   idle   0   10.99.0.42:51825\n")),
    "exit-tpk": (["home.vps", "exit"], YES, "", None),
    "exit-no-link": (["home.vps", "exit"], YES, "", _boba()),
    "client": (["home.boba", "client", "iphone"], YES, "", None),
    "client-lan": (["home.boba", "client", "mac", "--lan"], YES, "", None),
    "client-egress-lan-missing": (["home.boba", "client", "mac", "--egress", "--lan"], YES, "", None),
    "client-tpk": (["home.vps", "client", "mac"], YES, "", None),
    # The puck's own LAN (a router's): its jump, -p, mapped onto a /24 you pick.
    "exit-wgt-pucklan": (["home.boba", "exit"], YES, "", _boba(**PUCKLAN)),
    "test-pucklan": (["home.boba", "test"], {}, "", _boba(**PUCKLAN)),
    "status-pucklan": (["home.boba", "status"], {}, "", _boba(**PUCKLAN)),
    "client-puck": (["home.boba", "client", "mac", "--puck"], YES, "", _boba(JUMP_PUCKLAN="yes")),
    "client-puck-split": (["home.boba", "client", "mac", "--puck", "--allowed-ips", "192.168.101.0/24, 10.9.0.0/16"],
                          YES, "", _boba(**PUCKLAN)),
    "client-allowed-ips-empty": (["home.boba", "client", "mac", "--puck", "--allowed-ips"], YES, "",
                                 _boba(JUMP_PUCKLAN="yes")),
    "client-puck-missing": (["home.boba", "client", "mac", "--puck"], YES, "", None),
    "client-puck-and-lan": (["home.boba", "client", "mac", "--puck", "--lan"], YES, "", _boba(JUMP_PUCKLAN="yes")),
    "config-bad-puck-map": (["home.boba", "config"], {}, "",
                            _boba(JUMP_PUCKLAN="yes", JUMP_PUCKLAN_MAP="10.100.4.0/24")),
    "config-clash-puck-map": (["home.boba", "config"], {}, "", _both(_boba(**PUCKLAN), _mom_on_boba(**PUCKLAN))),
    "client-no-device": (["home.boba", "client"], YES, "", None),
    "mode-show": (["home.boba", "mode"], {}, "", None),
    "mode-set": (["home.boba", "mode", "--egress", "--lan"], {}, "", None),
    "mode-lan-alone": (["home.boba", "mode", "--lan"], {}, "", None),
    "disable": (["home.boba", "disable"], YES, "", None),
    # H1/H4: a list the gateway couldn't give stops; it's never read as "no jump" or "nothing on".
    "exit-wgt-list-fails": (["home.boba", "exit"], YES, "", _reply("wgt", "jump list", "", 255)),
    "disable-list-fails": (["home.boba", "disable"], YES, "", _reply("wgt", "client list --tsv", "", 255)),
    # Marked disabled, but a config is still on (a disable that stopped part-way): it goes off.
    "disable-again-finishes": (["home.boba", "disable"], YES, "", _boba(TPK_DISABLED="yes")),
    "disable-one-fails": (["home.boba", "disable"], YES, "", _reply("wgt", "client disable home.iphone", "", 1)),
    # tpk routing: the link is rebuilt without the clients' routing, and only then is it saved.
    "disable-tpk-linked": (["home.vps", "disable"], YES, "", _vps_linked),
    "disable-tpk-link-fails": (["home.vps", "disable"], YES, "", _both(
        _vps_linked, _reply("script", "wgt gateway link", "", 1))),
    "disable-device": (["home.boba", "disable", "iphone"], YES, "", None),
    "disable-tpk": (["home.vps", "disable"], YES, "", _boba()),
    "enable": (["home.boba", "enable"], YES, "", _boba(TPK_DISABLED="yes", TPK_DISABLED_CONFIGS="home.iphone")),
    "enable-nothing": (["home.boba", "enable"], YES, "", None),
    "status": (["home", "status"], {}, "", None),
    "status-one": (["home.vps", "status"], {}, "", None),
    "status-no-gateways": (["mom", "status"], {}, "", None),
    "test": (["home", "test"], {}, "", None),
    "test-fails": (["home.boba", "test"], {}, "", _reply("wgt", "jump test home", "jump home: FAIL no answer\n")),
    "test-dry": (["home", "test"], DRY, "", None),
    # Switched off on the puck's page: status says so; test skips what needs the link or the jumps.
    "status-page-off": (["home.boba", "status"], {}, "", _reply(
        "script", "puck.sh status", "UPLINK=eth0\nLAN=192.168.3.0/24\nIP=203.0.113.7\nHS wgpk_boba 41\n"
        "HS wgpke_boba down\nOFF boba clients\n")),
    "test-page-link-off": (["home.boba", "test"], {}, "", _reply(
        "script", "puck.sh test-link", "INFO  wgpk_boba and its jumps are switched off on the puck\nOFF=link\n")),
    "test-page-clients-off": (["home.boba", "test"], {}, "", _reply(
        "script", "puck.sh test-link", "PASS  the link answers\nINFO  its jumps are switched off\nOFF=clients\n")),
    # M9: a dry run changes nothing: no shell on the puck, no store files; either tool's flag.
    "ssh-dry": (["home", "ssh", "sudo", "reboot"], DRY, "", None),
    "new-dry": (["new", "kid", "--wifi"], DRY, "", None),
    "new-dry-wrt-flag": (["new", "kid"], {"WRT_DRY_RUN": "1"}, "", None),
    "wifi-list": (["home", "wifi"], {}, "", None),
    "wifi-add": (["home", "wifi", "add", "Bespin"], {}, "correct-horse\n", None),
    "wifi-add-short": (["home", "wifi", "add", "Bespin"], {}, "short\n", None),
    # H5: an empty password is never an open network by default.
    "wifi-add-eof": (["home", "wifi", "add", "Bespin"], {}, "", None),
    "wifi-add-empty-line": (["home", "wifi", "add", "Bespin"], {}, "\n", None),
    "wifi-add-open": (["home", "wifi", "add", "Cafe", "--open"], {}, "", None),
    "wifi-remove": (["home", "wifi", "remove", "Bespin"], {}, "", None),
    "wifi-sync": (["home", "wifi", "sync"], {}, "", _wifi("# mine\nBespin::correct-horse\nCafe::\n")),
    "wifi-sync-bad": (["home", "wifi", "sync"], {}, "", _wifi("Bespin\n")),
    "wifi-sync-missing": (["home", "wifi", "sync"], {}, "", None),
    "wifi-bad-sub": (["home", "wifi", "frob"], {}, "", None),
    "ap-list": (["home", "ap"], {}, "", None),
    "ap-sync": (["home", "ap", "sync"], {}, "", _ap("# mine\nhome-ap::correct-horse@5g\nap_radios=0,1\nguest::\n")),
    "ap-sync-bad": (["home", "ap", "sync"], {}, "", _ap("home-ap::short\n")),
    "ap-sync-missing": (["home", "ap", "sync"], {}, "", None),
    "ap-use": (["home", "ap", "use", "guest"], {}, "", None),
    "ap-bad-sub": (["home", "ap", "use"], {}, "", None),
    "https": (["home", "https"], {}, "", None),
    "https-off": (["home", "https", "off"], {}, "", None),
    "https-on": (["home", "https", "on"], {}, "", None),
    "https-bad": (["home", "https", "maybe"], {}, "", None),
    "dns": (["home", "dns"], {}, "", _reply("script", "puck.sh jump-dns", "DNS=on\n")),
    "dns-off": (["home", "dns", "off"], {}, "", _reply("script", "puck.sh jump-dns off", "DNS=off\n")),
    "dns-bad": (["home", "dns", "maybe"], {}, "", None),
    "ssh-config-none": (["home", "ssh-config"], {}, "", None),
    "ssh-config": (["home", "ssh-config"], {}, "", _cloudflare),
    "ssh-config-install": (["ssh-config", "install"], {}, "", _cloudflare),
    "init": (["home", "init"], {}, "", None),
    "update": (["home", "update"], {}, "", _pucknet_slot),
    "update-no-pucknet": (["home", "update"], {}, "", None),
    "update-dry": (["home", "update"], DRY, "", None),
    "init-cloudflare": (["home", "init"], {}, "", _cloudflare),
    "ssh-command": (["home", "ssh", "uptime"], {}, "", None),
    "reboot": (["home", "reboot"], {}, "", None),
    "shutdown": (["home", "shutdown"], YES, "", None),
    "shutdown-no-tty": (["home", "shutdown"], {}, "", None),
    "via-link": (["home", "test"], {}, "", _probe("pi@home.local", 255)),
    "unreachable": (["home", "test"], {}, "", _both(_probe("pi@home.local", 255), _probe("pi@10.99.0.6", 255))),
    "via-cloudflare": (["home", "test"], {}, "", _both(_cloudflare, _probe("pi@home.local", 255),
                                                       _probe("pi@10.99.0.6", 255))),
    "via-pucknet": (["home", "test"], {}, "", _both(_cloudflare, _pucknet_slot, _probe("pi@home.local", 255),
                                                    _probe("pi@10.99.0.6", 255))),
    "all": (["home.boba", "all"], YES, "", _wifi("Bespin::correct-horse\n")),
    "undo": (["home", "undo"], YES, "", None),
    "undo-one": (["home.boba", "undo"], YES, "", None),
    "undo-dry": (["home", "undo", "all"], DRY, "", None),
    "gateway-remove": (["home", "gateway", "remove", "vps"], YES, "", None),
    "gateway-remove-in-use": (["home", "gateway", "remove", "boba"], YES, "", _probe("pi@home.local", 255)),
    "gateway-add-tpk": (["home", "gateway", "add", "newgw"], YES, "", None),
    "gateway-add-wgt": (["home", "gateway", "add", "dengar"], YES, "", None),
    "gateway-add-exists": (["home", "gateway", "add", "boba"], YES, "", None),
    "gateway-add-dry": (["home", "gateway", "add", "dengar"], DRY, "", None),
    "gateway-add-none": (["home", "gateway", "add"], YES, "", None),
    "check": (["home", "check"], {}, "", _reply("script", "puck.sh check",
                                                "PASS  Debian\nINFO  the ethernet port is the uplink\n")),
    "check-clash": (["home", "check"], {}, "", _reply("script", "puck.sh check", "CLASH something\n", 1)),
    "port-show": (["home", "port"], {}, "", _reply("script", "puck.sh port", "PORT=wan\n")),
    "port-wan-no-tty": (["home", "port", "wan"], {}, "", None),
    "port-wan": (["home", "port", "wan"], YES, "", None),
    "port-bad": (["home", "port", "up"], {}, "", None),
    # The box's own LAN address (applwifi.cmd_lan, wrt-ctl's too): puck.conf's SSH_LAN follows an address.
    "lan-show": (["home", "lan"], {}, "", _reply("script", "puck.sh box-lan", "LAN=10.10.10.10/24\n")),
    "lan-set": (["home", "lan", "192.168.100.1/24"], YES, "", _both(
        _ssh_lan("10.10.10.10"), _reply("script", "puck.sh box-lan", "LAN=192.168.100.1/24\nWAS=10.10.10.10/24\n"))),
    "lan-bad": (["home", "lan", "192.168.100.1/33"], YES, "", None),
    "missing-gateway": (["home.nope", "link"], YES, "", None),
    "wgt-server-missing": (["home.boba", "config"], {}, "", _boba(WGT_SERVER="ghost")),
}
