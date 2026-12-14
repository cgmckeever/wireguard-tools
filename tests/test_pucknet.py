"""pucknet's Mac side: X25519 (RFC 7748), the fleet file, slots, keys and the peers each box holds."""

import base64
import json

import pytest

from wgt.ctl import pucknet
from wgt.ctl.x25519 import BASE, public_key, x25519
from wgt.errors import WgtError

H = bytes.fromhex
SECRET = base64.b64encode(bytes(range(32))).decode()


# --- X25519: RFC 7748's vectors ---

def test_x25519_rfc7748_single_vectors():
    assert x25519(H("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"),
                  H("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")).hex() == \
        "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552"
    assert x25519(H("4b66e9d4d1b4673c5ad22691957d6af5c11b6421e0ea01d42ca4169e7918ba0d"),
                  H("e5210f12786811d3f4b7959d0538ae2c31dbe7106fc03c3efc4cd549c715a493")).hex() == \
        "95cbde9476e8907d7aade45cb4b873f88b595a68799fa152e6f8f7647aac7957"


def test_x25519_rfc7748_diffie_hellman():
    alice = H("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
    bob = H("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    assert x25519(alice, BASE).hex() == "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
    assert x25519(bob, BASE).hex() == "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"
    shared = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"
    assert x25519(alice, x25519(bob, BASE)).hex() == x25519(bob, x25519(alice, BASE)).hex() == shared


def test_x25519_rfc7748_iterated_once():
    """The RFC's 1,000-round vector holds too, but takes seconds in plain Python: checked by hand."""
    assert x25519(BASE, BASE).hex() == "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079"


def test_public_key_is_base64_as_wg_pubkey_says():
    private = base64.b64encode(H("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")).decode()
    assert public_key(private) == base64.b64encode(
        H("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")).decode()


# --- keys from the secret ---

def test_keys_are_deterministic_clamped_and_differ_by_slot():
    f = pucknet.Fleet(SECRET)
    keys = [pucknet.private_key(f, n) for n in (1, 2, 3)]
    assert keys == [pucknet.private_key(pucknet.Fleet(SECRET), n) for n in (1, 2, 3)]
    assert len(set(keys)) == 3
    for k in keys:
        b = base64.b64decode(k)
        assert len(b) == 32 and b[0] & 7 == 0 and b[31] & 128 == 0 and b[31] & 64
    other = pucknet.Fleet(base64.b64encode(bytes(32)).decode())
    assert pucknet.private_key(other, 1) != keys[0]


def test_the_psk_differs_from_every_key_and_changes_with_its_number():
    f = pucknet.Fleet(SECRET)
    p1 = pucknet.psk(f)
    assert p1 not in {pucknet.private_key(f, n) for n in range(1, 20)}
    f.psk = 2
    assert pucknet.psk(f) != p1 and len(base64.b64decode(pucknet.psk(f))) == 32


# --- the file ---

def test_the_file_round_trips():
    f = pucknet.Fleet(SECRET, 3, {"a": pucknet.Slot(1), "pi": pucknet.Slot(2, map=False),
                                  "gone": pucknet.Slot(3, revoked="2026-12-13")})
    text = pucknet.format_fleet(f)
    assert json.loads(text)["slots"] == {"a": {"slot": 1}, "pi": {"slot": 2, "map": False},
                                         "gone": {"slot": 3, "revoked": "2026-12-13"}}
    assert pucknet.parse(text) == f
    assert pucknet.parse("") is None and pucknet.parse(None) is None


@pytest.mark.parametrize("text, said", [
    ("[]", "want"),
    ('{"secret": "short"}', "want"),
    (json.dumps({"secret": SECRET, "psk": 0}), '"psk" is a number'),
    (json.dumps({"secret": SECRET, "slots": {"a": {"slot": 0}}}), "bad slot for 'a'"),
    (json.dumps({"secret": SECRET, "slots": {"a": {"slot": 1, "revoked": "today"}}}), "bad slot"),
    (json.dumps({"secret": SECRET, "slots": {"a": {"slot": 1}, "b": {"slot": 1}}}), "slot 1 is both a's and b's"),
    ("{", "not JSON"),
])
def test_a_bad_file_is_refused(text, said):
    with pytest.raises(WgtError, match=said):
        pucknet.parse(text)


# --- slots ---

def test_slots_count_up_and_are_never_given_twice():
    f = pucknet.Fleet(SECRET)
    assert [pucknet.assign(f, n, True)[0].slot for n in ("a", "b", "c")] == [1, 2, 3]
    assert pucknet.assign(f, "b", True) == (pucknet.Slot(2), False)        # a second run keeps it
    pucknet.revoke(f, "c", "2026-12-13")
    assert pucknet.assign(f, "d", True)[0].slot == 4                          # 3 stays taken
    with pytest.raises(WgtError, match="revoked on 2026-12-13"):
        pucknet.assign(f, "c", True)


def test_a_box_set_up_before_pucknet_gets_the_next_slot_at_its_first_run():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "b": pucknet.Slot(2)})
    s, new = pucknet.assign(f, "old-box", True)
    assert (s.slot, new) == (3, True) and pucknet.assign(f, "old-box", True) == (s, False)


def test_revoking_an_unknown_box_is_refused():
    with pytest.raises(WgtError, match="has no pucknet slot"):
        pucknet.revoke(pucknet.Fleet(SECRET), "nobody", "2026-12-13")


# --- peers ---

def test_a_box_in_a_three_box_fleet_holds_two_peers_and_eight_spare():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "b": pucknet.Slot(2), "c": pucknet.Slot(3)})
    ps = pucknet.peers(f, "a")
    assert [p.slot for p in ps] == [2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    for p in ps:
        assert p.allowed == [f"10.102.0.{p.slot}/32", f"10.102.{p.slot}.0/24"]
        assert p.public_key == public_key(pucknet.private_key(f, p.slot))


def test_a_new_box_on_a_spare_slot_is_already_held_by_the_others():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "b": pucknet.Slot(2)})
    before = pucknet.peers(f, "a")
    pucknet.assign(f, "new", True)
    after = pucknet.peers(f, "a")[1]                        # slot 3: the same key and addresses
    assert (after.slot, after.public_key, after.allowed) == (before[1].slot, before[1].public_key, before[1].allowed)
    assert (before[1].name, after.name) == ("-", "new")      # its name only once the others are run
    assert len(pucknet.peers(f, "a")) == 2 + pucknet.SPARE   # topped back up at its next run


def test_a_pi_pucks_peer_carries_its_address_only():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "pi": pucknet.Slot(2, map=False)})
    assert pucknet.peers(f, "a")[0].allowed == ["10.102.0.2/32"]


def test_a_revoked_slot_has_no_peer_and_isnt_spare():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "b": pucknet.Slot(2, revoked="2026-12-13")})
    assert 2 not in [p.slot for p in pucknet.peers(f, "a")]


def test_the_peers_file_names_the_box_and_holds_no_private_key():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1), "pi": pucknet.Slot(2, map=False)})
    text = pucknet.peers_text(f, "pi")
    lines = text.splitlines()
    assert lines[0] == "slot 2 nomap join host"
    assert lines[1] == f"peer 1 {pucknet.slot_public_key(f, 1)} 10.102.0.1/32,10.102.1.0/24 a"
    assert lines[2].startswith("peer 3 ") and lines[2].endswith(" -")      # a spare slot: no name
    assert pucknet.private_key(f, 2) not in text and SECRET not in text and pucknet.psk(f) not in text


# --- the file in the store ---

@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "wg-tunnels"))
    return tmp_path / "wg-tunnels"


def test_the_first_run_makes_the_file_0600_and_gives_slot_1(store):
    fleet, slot, notes = pucknet.slot_for("fruit", True, "2026-12-13")
    path = store / "fleet" / "pucknet.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    assert slot.slot == 1 and any("back it up" in n for n in notes) and any("slot 1" in n for n in notes)
    assert pucknet.load() == fleet
    again, slot2, notes2 = pucknet.slot_for("fruit", True, "2026-12-13")
    assert (slot2.slot, notes2, again.secret) == (1, [], fleet.secret)
    assert pucknet.slot_for("nug", True, "2026-12-13")[1].slot == 2


def test_nothing_a_box_is_given_holds_the_secret(store):
    fleet, _, _ = pucknet.slot_for("fruit", True, "2026-12-13")
    pucknet.slot_for("nug", True, "2026-12-13")
    files = pucknet.box_files(pucknet.load(), "fruit")
    assert set(files) == {"key", "psk", "peers"}
    assert all(fleet.secret not in t for t in files.values())
    assert files["key"] == pucknet.private_key(fleet, 1) + "\n" and files["psk"] == pucknet.psk(fleet) + "\n"
    assert pucknet.private_key(fleet, 2) not in "".join(files.values())     # the other box's key


def test_after_the_psk_is_replaced_only_the_boxes_run_since_hold_it(store):
    """A stolen box keeps the old PSK: config level here; the handshake is checked live."""
    for n in ("a", "b", "c"):
        pucknet.slot_for(n, True, "2026-12-13")
    old = {n: pucknet.box_files(pucknet.load(), n)["psk"] for n in ("a", "b", "c")}
    fleet = pucknet.load()
    fleet.psk += 1
    pucknet.save(fleet)
    new = {n: pucknet.box_files(pucknet.load(), n)["psk"] for n in ("a", "b")}
    assert new["a"] == new["b"] != old["c"]


def test_the_switches_round_trip_and_are_left_out_while_on():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1)})
    assert json.loads(pucknet.format_fleet(f))["slots"]["a"] == {"slot": 1}
    pucknet.switch(f, "a", "join", False)
    pucknet.switch(f, "a", "host", False)
    text = pucknet.format_fleet(f)
    assert json.loads(text)["slots"]["a"] == {"slot": 1, "join": False, "host": False}
    assert pucknet.parse(text) == f
    assert pucknet.peers_text(f, "a").splitlines()[0] == "slot 1 map nojoin nohost"
    pucknet.switch(f, "a", "join", True)
    assert json.loads(pucknet.format_fleet(f))["slots"]["a"] == {"slot": 1, "host": False}


def test_a_switch_needs_a_known_box_and_name():
    f = pucknet.Fleet(SECRET, slots={"a": pucknet.Slot(1)})
    with pytest.raises(WgtError, match="switches are join and host"):
        pucknet.switch(f, "a", "both", False)
    with pytest.raises(WgtError, match="no pucknet slot"):
        pucknet.switch(f, "b", "join", False)


# --- what status says of it (wrt-ctl and tpk-ctl status; the pages say the same) ---

def test_status_words_say_each_box_and_which_way():
    text = ("UPLINK=phy0-sta0\nPUCKNET_SLOT=2\n"
            "PUCKNET 10.102.0.1 5 192.168.100.1:52100 mcnugget eth0.1\n"
            "PUCKNET 10.102.0.3 200 10.20.30.140:52100 - -\n")
    assert pucknet.status_words(text) == (
        "slot 2 (10.102.0.2): mcnugget (10.102.0.1), the box this one is cabled into (eth0.1, 192.168.100.1), "
        "handshake 5s ago; a box at 10.102.0.3, cabled into this one (10.20.30.140), handshake 3m ago")


def test_status_words_with_no_box_linked_and_with_no_pucknet():
    assert pucknet.status_words("PUCKNET_SLOT=1\n") == "slot 1 (10.102.0.1): no box linked now"
    assert pucknet.status_words("UPLINK=eth0\n") == ""          # not set up: status says nothing


def test_wrt_status_ends_with_pucknet():
    from wgt.wrt.status import status_text
    out = status_text("ACTIVE=none\nKILLSWITCH=off\nUPLINK=eth0.1\nPUCKNET_SLOT=2\n"
                      "PUCKNET 10.102.0.1 5 192.168.100.1:52100 mcnugget eth0.1\n")
    assert out.splitlines()[-1].startswith("pucknet: slot 2 (10.102.0.2): mcnugget (10.102.0.1), the box this")
    assert "pucknet" not in status_text("ACTIVE=none\nKILLSWITCH=off\n")
