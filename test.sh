#!/usr/bin/env bash
# test.sh — Run the tests (and lint) on this machine (no root, no server needed).
# The first run creates .venv/ with pytest, ruff and mypy; later runs reuse it.
#   ./test.sh            all tests
#   ./test.sh -k exit    only tests whose name matches "exit" (any pytest option works)
#   ./test.sh lint       ruff and mypy (settings in pyproject.toml)
#   ./test.sh all        lint, then the tests in parallel (WGT_JOBS=<n>; 1: one process).
#                        CI runs this, and the pre-commit hook when a commit touches the box scripts.
#   ./test.sh quick      all, without the shell tests (marked "shell", tests/conftest.py): the
#                        pre-commit hook's run for anything else.
#   ./test.sh hooks      use .githooks/ (the pre-commit hook) in this clone
set -euo pipefail
cd "$(dirname "$0")"
if [ "${1:-}" = hooks ]; then
    git config core.hooksPath .githooks
    echo "pre-commit hook on: each commit runs ./test.sh all first (quick, or a whitespace check, when it can)"
    exit 0
fi
RUFF=0.17.4     # also in pyproject.toml (CI runs this script, so it uses this pin)
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c 'import pytest, ruff, mypy' 2>/dev/null \
    || [ "$(.venv/bin/ruff --version)" != "ruff $RUFF" ]; then
    echo "==> Setting up .venv with pytest, ruff and mypy (first run only)"
    python3 -m venv .venv
    .venv/bin/pip install -q pytest "ruff==$RUFF" mypy
fi
lint() {
    .venv/bin/ruff check wgt tests
    .venv/bin/mypy
}
# parallel <pytest args>: the suite as WGT_JOBS pytest processes side by side (default: the CPUs,
# at most 8), each taking every n-th test (tests/conftest.py, WGT_SHARD) with its own --basetemp; one
# "N passed" line at the end; any shard failing fails the run, with that shard's output shown.
parallel() {
    local n dir k pid rc=0 total=0 skipped=0 pids=()
    n=${WGT_JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}
    [ "$n" -gt 8 ] && n=8
    if [ "$n" -le 1 ]; then .venv/bin/python -m pytest -q tests "$@"; return; fi
    dir=$(mktemp -d "${TMPDIR:-/tmp}/wgt-test.XXXXXX")
    for k in $(seq 0 $((n - 1))); do
        WGT_SHARD="$k/$n" .venv/bin/python -m pytest -q -p no:cacheprovider --basetemp="$dir/t$k" tests "$@" \
            > "$dir/out$k" 2>&1 &
        pids+=($!)
    done
    for pid in "${pids[@]}"; do      # each by its pid: works on any bash (macOS ships 3.2)
        wait "$pid" || rc=1
    done
    for k in $(seq 0 $((n - 1))); do
        total=$((total + $(grep -Eo '[0-9]+ passed' "$dir/out$k" | tail -1 | grep -Eo '[0-9]+' || echo 0)))
        skipped=$((skipped + $(grep -Eo '[0-9]+ skipped' "$dir/out$k" | tail -1 | grep -Eo '[0-9]+' || echo 0)))
        if grep -Eq '[0-9]+ (failed|error)' "$dir/out$k"; then rc=1; cat "$dir/out$k"; fi
    done
    chmod -R u+rwX "$dir" 2>/dev/null; rm -rf "$dir" 2>/dev/null || true   # some tests leave unreadable dirs
    echo "$total passed, $skipped skipped (in $n parallel runs)"
    return "$rc"
}
case "${1:-}" in
    lint) lint ;;
    all)  shift; lint; parallel "$@" ;;
    quick) shift; lint; parallel -m "not shell" "$@" ;;
    *)    exec .venv/bin/python -m pytest -q tests "$@" ;;
esac
