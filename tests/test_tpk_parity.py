"""bin/tpk-ctl does what it did: each scenario's exit code, output, calls and
changed files match its golden (tests/golden/tpk/<name>.txt, first recorded from
the shell tpk-ctl.sh it replaced). TPK_RECORD=1 rewrites them, for a deliberate
change: read the diff."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tpk.harness import fresh
from tpk.scenarios import SCENARIOS

GOLDEN = Path(__file__).resolve().parent / "golden" / "tpk"


def header(name, args, env, stdin):
    shown_env = " ".join(f"{k}={v}" for k, v in sorted(env.items()))
    return f"# {name}\n$ {shown_env + ' ' if shown_env else ''}tpk-ctl {' '.join(args)}\n" + (
        f"< {stdin!r}\n" if stdin else "")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scenario(name, tmp_path):
    args, env, stdin, setup = SCENARIOS[name]
    bench = fresh(tmp_path / "bench")
    if setup:
        setup(bench)
    got = header(name, args, env, stdin) + bench.run(args, env, stdin)
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("TPK_RECORD"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        path.write_text(got)
        return
    assert got == path.read_text()
