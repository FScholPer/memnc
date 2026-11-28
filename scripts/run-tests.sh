#!/usr/bin/env bash
# P4/Q1/Q2 Gate-Runner: shields the repo venv from a contaminated PYTHONPATH,
# then runs ruff + the full test suite with a coverage gate.
#
# Why: the retros flagged that a leaked PYTHONPATH/PYTHONHOME from the host
# environment (e.g. Hermes' Python 3.14 venv) silently poisons the repo's
# Python 3.12 venv: "cannot import name 'ArgsKwargs' from 'pydantic_core'".
# Every repo-local pytest/commit run MUST go through this script so the leak
# is stripped deterministically.
#
# Usage:  ./scripts/run-tests.sh [pytest args...]
# Also:   ./scripts/run-tests.sh --collect-only   (fast import sanity check)

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

PY="${VENV_PY:-.venv/bin/python}"
# Strip host-injected env that poisons the repo venv.
unset PYTHONPATH PYTHONHOME

if [ ! -x "$PY" ]; then
    echo "error: venv interpreter not found: $PY" >&2
    exit 3
fi

# Coverage gate (Q2): fail if below the threshold in pyproject [tool.coverage.run].
COV_FLAGS=(--cov=memnc --cov-report=term-missing:skip-covered --cov-branch)
COV_FLAGS+=(-m "not integration")   # integration needs a live NATS; run those separately (Q3)

echo "==> [1/2] ruff check src tests" 
.venv/bin/ruff check src tests

echo "==> [2/2] pytest (coverage gate active)"
# shellcheck disable=SC2068
"$PY" -m pytest tests/ -q -p no:cacheprovider "${COV_FLAGS[@]}" "$@"