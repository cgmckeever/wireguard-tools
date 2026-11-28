"""server.guard_default_route: setup stops (and stops WARP) when the default route went
into one of wgt's own interfaces; one that moved to another real gateway is recorded."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from wgt import host, ops, server
from wgt.errors import WgtError

WAS = "default via 203.0.113.1 dev eth0 proto dhcp"


def ctx_with(now, monkeypatch):
    saved, calls = {}, []
    monkeypatch.setattr(host, "default_route", lambda r: now)
    monkeypatch.setattr(ops, "state_set", lambda ctx, k, v: saved.__setitem__(k, v))
    runner = SimpleNamespace(dry_run=False, run=lambda args, check=True: calls.append(list(args)))
    ctx = SimpleNamespace(runner=runner, snap=SimpleNamespace(state=f"DEFAULT_ROUTE={WAS}\n"),
                          out=SimpleNamespace(warn=lambda *a: None),
                          cfg=SimpleNamespace(WARP_IF="warp", WG_IF="wg0"))
    return ctx, saved, calls


def test_a_new_real_gateway_is_recorded(monkeypatch):
    now = "default via 203.0.113.9 dev eth0 proto dhcp"
    ctx, saved, calls = ctx_with(now, monkeypatch)
    server.guard_default_route(ctx)
    assert saved == {"DEFAULT_ROUTE": now} and calls == []


@pytest.mark.parametrize("now", ["default dev warp scope link", "default dev wx-par-fr scope link",
                                 "default dev wg0 scope link", "", "default via 10.0.0.1 dev ens4",
                                 "default dev tun0 scope link"])
def test_a_route_on_another_interface_stops_setup(monkeypatch, now):
    ctx, saved, calls = ctx_with(now, monkeypatch)
    with pytest.raises(WgtError, match="default route changed"):
        server.guard_default_route(ctx)
    assert saved == {} and calls == [["systemctl", "stop", "wg-quick@warp"]]


def test_the_same_route_changes_nothing(monkeypatch):
    ctx, saved, calls = ctx_with(WAS, monkeypatch)
    server.guard_default_route(ctx)
    assert saved == {} and calls == []
