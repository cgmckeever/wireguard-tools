"""units.start_unit: bringing a stopped wg0 back. Up first, so a failed `systemctl
enable` (a broken symlink, /etc full) warns instead of leaving every client offline."""

from __future__ import annotations

from types import SimpleNamespace

from wgt import live, units


class Runner:
    def __init__(self, enable_ok: bool):
        self.calls, self.enable_ok = [], enable_ok

    def step(self, *a):
        pass

    def run(self, args, check=True):
        self.calls.append(list(args))
        return ""

    def attempt(self, args):
        self.calls.append(list(args))
        return self.enable_ok if args[:2] == ["systemctl", "enable"] else True


def test_a_failed_enable_still_brings_wg0_up(monkeypatch):
    warned = []
    monkeypatch.setattr(live, "if_exists", lambda r, ifc: False)
    r = Runner(enable_ok=False)
    ctx = SimpleNamespace(runner=r, out=SimpleNamespace(warn=warned.append, info=lambda *a: None))
    units.start_unit(ctx, "wg0", changed=True, ask=False)
    assert r.calls[0] == ["systemctl", "restart", "wg-quick@wg0"]       # up before anything can fail
    assert warned and "couldn't be enabled at boot" in warned[0]
