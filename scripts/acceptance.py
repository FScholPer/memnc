#!/usr/bin/env python3
"""Acceptance evidence for a change set (the layer above ruff + pytest).

Automated gates prove the change is *mechanically* clean; they say nothing about
whether it is the right change. This script collects the mechanical evidence and
the risk flags a reviewer needs, so the final acceptance is a review of facts
instead of a re-run of the test suite by hand.

Usage:
    scripts/acceptance.py [--base origin/main] [--skip-tests]

Exit codes: 0 = automated gates pass (review still required), 1 = gate failed.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Files that need a closer look than "tests are green": they change how the mesh
# behaves in production or can leak data.
RISK_PATTERNS = [
    (re.compile(r"^src/memnc/(orchestrator|worker|agent|bus|acl|schema)\.py$"), "runtime core"),
    (re.compile(r"^src/memnc/(backends|mcp)/"), "inference / tool boundary"),
    (re.compile(r"^src/memnc/cli\.py$"), "operator surface"),
    (re.compile(r"docker-compose\.ya?ml$"), "deployment"),
    (re.compile(r"^scripts/.*\.(sh|py)$"), "host-side automation"),
    (re.compile(r"secrets/|\.env"), "credentials"),
]


def run(cmd: list[str], *, timeout: int = 600) -> tuple[int, str]:
    proc = subprocess.run(
        cmd, cwd=str(REPO), capture_output=True, text=True, timeout=timeout, check=False
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def changed_files(base: str) -> list[str]:
    rc, out = run(["git", "diff", "--name-only", f"{base}...HEAD"])
    if rc != 0:
        rc, out = run(["git", "diff", "--name-only", "HEAD~1..HEAD"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def diffstat(base: str) -> str:
    rc, out = run(["git", "diff", "--stat", f"{base}...HEAD"])
    if rc != 0:
        rc, out = run(["git", "diff", "--stat", "HEAD~1..HEAD"])
    return out or "(no diff)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="diff base (default origin/main)")
    parser.add_argument("--skip-tests", action="store_true", help="skip pytest (fast, not acceptable)")
    args = parser.parse_args()

    results: list[tuple[str, bool, str]] = []

    rc, out = run([sys.executable, "scripts/check_no_personal.py"])
    results.append(("personal-info scan", rc == 0, out.splitlines()[-1] if out else ""))

    rc, out = run([str(REPO / ".venv/bin/ruff"), "check", "src", "tests"])
    results.append(("ruff", rc == 0, out.splitlines()[-1] if out else ""))

    if args.skip_tests:
        results.append(("pytest", False, "SKIPPED - not acceptable for acceptance"))
    else:
        rc, out = run([sys.executable, "-m", "pytest", "tests", "-q"], timeout=1200)
        tail = [line for line in out.splitlines() if "passed" in line or "failed" in line]
        results.append(("pytest", rc == 0, tail[-1] if tail else out.splitlines()[-1]))

    files = changed_files(args.base)
    src = [f for f in files if f.startswith("src/")]
    tests = [f for f in files if f.startswith("tests/")]
    flags: list[str] = []
    if src and not tests:
        flags.append("src changed without a test change")
    for path in files:
        for pattern, label in RISK_PATTERNS:
            if pattern.search(path):
                flags.append(f"{label}: {path}")
                break

    print("ACCEPTANCE REPORT")
    print("=" * 60)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL':<4} {name:<22} {detail[:90]}")
    print()
    print(f"base: {args.base}")
    print(diffstat(args.base))
    print()
    if flags:
        print("risk flags:")
        for flag in dict.fromkeys(flags):
            print(f"  ! {flag}")
    else:
        print("risk flags: none")
    print()
    print("review checklist (Hermes / a strong model, never the authoring worker):")
    for item in (
        "the change fixes the stated problem, not a neighbouring one",
        "new tests assert behaviour, not implementation details",
        "error paths fail closed (auth, secrets, drains)",
        "operator docs/CLI help updated where behaviour changed",
        "no --no-verify in the commits under review",
    ):
        print(f"  [ ] {item}")
    automated = all(ok for _, ok, _ in results)
    print()
    print("verdict:", "AUTOMATED PASS - REVIEW REQUIRED" if automated else "AUTOMATED FAIL")
    return 0 if automated else 1


if __name__ == "__main__":
    raise SystemExit(main())
