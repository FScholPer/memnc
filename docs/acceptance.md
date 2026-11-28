# Acceptance: three layers, one sign-off

Nothing reaches `main`, and nothing reaches a node, on the strength of "the tests
passed". Acceptance has three layers, and the last one is a judgement call made
by a reviewer — Hermes or a strong model — never by the worker that wrote the
change.

## Layer 1 — automated gates (mechanical, blocking)

| gate | command | blocks |
| --- | --- | --- |
| personal-info scan | `scripts/check_no_personal.py` | names, phone numbers, addresses in tracked files |
| lint | `ruff check src tests` | 33 findings were open on 2026-11-28; now 0 |
| unit tests | `pytest tests -q` | 1007 passed, 5 skipped (baseline) |
| secrets | gitleaks (CI) | keys in history |

`git commit` runs all three locally (`scripts/hooks/pre-commit`); `git push` runs
`scripts/acceptance.py` (`scripts/hooks/pre-push`), which also prints the diffstat
and risk flags. CI runs the same lint + tests on every push.

**`--no-verify` is not a workflow.** It was used twice during the mesh update
work while the repo-wide ruff gate was red; both commits are clean now, but the
bypass is what let a red gate sit in the tree. If the gate is red, fix the gate.

## Layer 2 — acceptance evidence

```bash
.venv/bin/python scripts/acceptance.py --base origin/main
```

Output: gate results, diffstat, risk flags, and the review checklist. It exits
non-zero if any automated gate fails. Risk flags are not errors — they say where
a reviewer has to look:

- `src changed without a test change`
- `runtime core`, `inference / tool boundary`, `operator surface`, `deployment`,
  `host-side automation`, `credentials`

## Layer 3 — review and sign-off (Hermes or a strong model)

The reviewer reads the diff, not the summary, and answers:

- does the change fix the stated problem, not a neighbouring one?
- do new tests assert behaviour, not implementation details?
- do error paths fail closed (auth, secrets, drains, retries)?
- are operator docs and CLI help updated where behaviour changed?
- is there any `--no-verify` in the commits under review?

Sign-off is recorded in the commit message of the accepting commit:

```
Acceptance: reviewed by <model> @ <date>
Evidence: scripts/acceptance.py --base <sha>  (gates: ruff 0, pytest 1007p/5s)
Residual risk: <what was not verified, or "none known">
```

A change without that trailer is unaccepted, even when CI is green.

## Why the split

The mesh's own critic reviews *task output* (does the produced file meet the
task?). This document is about *repo changes* — the code the mesh and its
operators run. They are different questions and must not be collapsed: a task can
be DONE and its patch still unacceptable, and vice versa.
