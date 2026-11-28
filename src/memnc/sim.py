"""Self-Improvement Memory (SIM) for the mesh harness.

Implements the memory described in arXiv 2611.18856 (Self-Improvement Memory
Enables Continual Recursive Self-Improvement) on top of the observation ledger
we already deposit (§14.12/14.13): the ledger records *what happened*, SIM adds
*which harness problem it was, what we changed for it, why, what we predicted,
and what the change actually did*.

Entry = (root cause, attempts[]), attempts are of two kinds:
  * "edit"      — a harness modification: component, change, rationale,
                  prediction, verdict (retain / revise / replace / remove),
                  provenance (model, benchmark, round, task ids)
  * "observed"  — one finished task that exercised the root cause; carries the
                  observed outcome and the same provenance

Identical root-cause text merges into one entry and keeps its history, so an
edit that was later replaced stays visible (paper §3.2). The proposer/selector
read `digest()`; humans read `meshctl sim`.

Storage is a single JSON file next to the experience store (atomic rewrite).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memnc.observations import TaskObservation

# Root causes we actually hit. The classifier maps a task error / symptom onto
# one of these; unknown ones become "unclassified:<slug>" so nothing is lost.
ROOT_CAUSES: dict[str, str] = {
    "agent-overexploration": "Agent burns its tool budget exploring and never produces a plan/answer",
    "output-truncation": "Completion hit num_predict and was cut off (finish_reason=length)",
    "inference-unreachable": "Model endpoint refused or dropped the connection",
    "critic-rejection-loop": "Critic rejects every revision until max_revisions",
    "malformed-tool-arguments": "Tool call arrived with empty/truncated arguments",
    "claim-starvation": "Workers withdraw from claiming, tasks sit in RECEIVED",
    "missing-section-hallucination": "Agent claims a document section is missing without searching",
    "routing-model-mismatch": "Node advertises a model it cannot actually serve",
    "nats-no-responders": "NATS request had no responders (bus/service down)",
    "stale-harness-image": "Running container predates the code fix it should contain",
    "driver-watch-stall": "Backlog driver blocks on a terminal task until the 30 min watch timeout",
    "roadmap-context-missing": "Planner reasons about a document it only saw as a short excerpt",
}

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"tool step limit", re.I), "agent-overexploration"),
    (re.compile(r"finish_reason='length'|empty answer", re.I), "output-truncation"),
    (re.compile(r"connection attempts failed|connect error|connection refused", re.I), "inference-unreachable"),
    (re.compile(r"http 5\d\d|http 4\d\d|bad request", re.I), "inference-http-error"),
    (re.compile(r"max revisions reached", re.I), "critic-rejection-loop"),
    (re.compile(r"missing required argument|missing_arguments", re.I), "malformed-tool-arguments"),
    (re.compile(r"no responders", re.I), "nats-no-responders"),
    (re.compile(r"invalid coder output|no json object", re.I), "coder-invalid-json"),
    (re.compile(r"deliverables? below verify|verify_min|acceptance", re.I), "acceptance-mismatch"),
    (re.compile(r"artifact apply failed|errno 17|file exists", re.I), "artifact-apply-collision"),
    (re.compile(r"timed out after \d+ ?s|coder timed out", re.I), "coder-timeout"),
    (re.compile(r"context (overflow|size|length)", re.I), "context-overflow"),
    (re.compile(r"not found for url|model .*not found|404", re.I), "routing-model-mismatch"),
    (re.compile(r"econnrefused|cannot connect to api|unable to connect", re.I), "inference-unreachable"),
    (re.compile(r"invalid planner output|output must be a json object", re.I), "planner-invalid-json"),
    (re.compile(r"worker timed out", re.I), "worker-timeout"),
    (re.compile(r"internal server error|server error 5\d\d", re.I), "inference-http-error"),
]

_PATH_RE = re.compile(r"(/[\w./-]+|[a-z_]+\.(?:py|md|json|txt|yaml|yml|sh))")
_NUM_RE = re.compile(r"\b\d+\b")


def _fallback_slug(text: str) -> str:
    """Group free-text errors by shape, not by task-specific ids/paths.

    Two errors that differ only in a file name, a line count or a temp path are
    the same harness problem and must merge into one SIM entry (paper §3.2).
    """
    flat = _PATH_RE.sub("<path>", text.lower())
    flat = _NUM_RE.sub("<n>", flat)
    slug = re.sub(r"[^a-z0-9]+", "-", flat)[:64].strip("-")
    return f"unclassified:{slug or 'unknown'}"

VERDICTS = ("retain", "revise", "replace", "remove", "unknown")


def classify(error: str | None, *, outcome: str = "") -> str | None:
    """Map a failure to a root-cause id; None for successful tasks."""
    if outcome == "done" and not error:
        return None
    text = error or ""
    for pattern, root in _PATTERNS:
        if pattern.search(text):
            return root
    if not text:
        return None
    return _fallback_slug(text)


def _dt(value: object) -> datetime:
    """Parse a stored timestamp for comparison.

    Entries come from two writers with different formats: observations carry
    ``...T01:08:52Z`` (seconds, Z) while the store writes microseconds with
    ``+00:00``. Comparing those as strings puts ``Z`` *after* ``.`` and flips
    before/after, so every comparison goes through this parser.
    """
    text = str(value or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _now() -> str:
    """Microsecond ISO timestamp.

    Second precision made an edit and an observation in the same second
    indistinguishable, so evidence counted pre-edit failures as post-edit runs
    (and vice versa). Ordering must be unambiguous.
    """
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass
class SimStore:
    """Problem-grouped memory of harness edits and their measured outcomes."""

    path: Path
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    runs: list[dict[str, Any]] = field(default_factory=list)

    # -- persistence ---------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> SimStore:
        p = Path(path)
        store = cls(path=p)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            store.entries = dict(data.get("entries") or {})
            store.runs = list(data.get("runs") or [])
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "root_causes": ROOT_CAUSES,
            "entries": self.entries,
            "runs": self.runs,
        }
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".sim-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # -- writes --------------------------------------------------------------
    def _entry(self, root_cause: str, symptom: str = "") -> dict[str, Any]:
        entry = self.entries.get(root_cause)
        if entry is None:
            entry = {
                "root_cause": root_cause,
                "description": ROOT_CAUSES.get(root_cause, ""),
                "symptom": symptom,
                "first_seen": _now(),
                "attempts": [],
            }
            self.entries[root_cause] = entry
        elif symptom and not entry.get("symptom"):
            entry["symptom"] = symptom
        return entry

    def record_edit(
        self,
        root_cause: str,
        *,
        component: str,
        change: str,
        rationale: str,
        prediction: str = "",
        verdict: str = "unknown",
        provenance: dict[str, Any] | None = None,
        symptom: str = "",
        at: str | None = None,
    ) -> dict[str, Any]:
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")
        entry = self._entry(root_cause, symptom)
        attempt = {
            "kind": "edit",
            "at": at or _now(),
            "component": component,
            "change": change,
            "rationale": rationale,
            "prediction": prediction,
            "verdict": verdict,
            "provenance": provenance or {},
        }
        entry["attempts"].append(attempt)
        return attempt

    def observe(self, obs: TaskObservation) -> str | None:
        """Record one finished task: its run (exposure) and, if it failed, the cause."""
        models = obs.model_names()
        at = obs.observed_at or _now()
        if not any(r.get("task_id") == obs.task_id for r in self.runs):
            self.runs.append(
                {"task_id": obs.task_id, "at": at, "outcome": obs.outcome, "models": models}
            )
        root = classify(obs.error, outcome=obs.outcome)
        if root is None:
            return None
        entry = self._entry(root, symptom=(obs.error or "")[:400])
        if any(a.get("task_id") == obs.task_id for a in entry["attempts"]):
            return root
        entry["attempts"].append(
            {
                "kind": "observed",
                "at": at,
                "task_id": obs.task_id,
                "outcome": obs.outcome,
                "error": (obs.error or "")[:400],
                "revisions": obs.revisions,
                "critic_verdict": obs.critic_verdict,
                "provenance": {
                    "route": obs.route,
                    "models": models,
                    "origin_node": obs.origin_node,
                    "task": obs.task[:160],
                },
            }
        )
        return root

    def sync(self, observations: Iterable[TaskObservation]) -> dict[str, int]:
        """Fold a batch of observations in; returns per-root counts of new failures."""
        added: dict[str, int] = {}
        for obs in observations:
            before = sum(len(e["attempts"]) for e in self.entries.values())
            root = self.observe(obs)
            if root:
                after = sum(len(e["attempts"]) for e in self.entries.values())
                if after > before:
                    added[root] = added.get(root, 0) + (after - before)
        return added

    # -- reads ---------------------------------------------------------------
    def problems(self) -> list[dict[str, Any]]:
        def last(entry: dict[str, Any]) -> tuple[str, int]:
            edits = [a for a in entry["attempts"] if a["kind"] == "edit"]
            seen = [a for a in entry["attempts"] if a["kind"] == "observed"]
            return (edits[-1]["verdict"] if edits else "-"), len(seen)

        rows = []
        for entry in self.entries.values():
            verdict, observed = last(entry)
            edits = [a for a in entry["attempts"] if a["kind"] == "edit"]
            rows.append(
                {
                    "root_cause": entry["root_cause"],
                    "edits": len(edits),
                    "observed": observed,
                    "last_verdict": verdict,
                    "last_edit": edits[-1]["change"] if edits else "",
                    "last_seen": max((a["at"] for a in entry["attempts"]), default=""),
                }
            )
        return sorted(rows, key=lambda r: (r["observed"], r["last_seen"]), reverse=True)

    def show(self, root_cause: str) -> dict[str, Any] | None:
        return self.entries.get(root_cause)

    def digest(self, limit: int = 12, model: str = "") -> str:
        """Compact block for the proposer/selector: one line per root cause.

        With a non-empty ``model`` only root causes observed on that model are
        shown, so a proposer sees the failure history that actually applies to
        the backend it is about to steer.
        """
        rows = [r for r in self.problems() if r["edits"] or r["observed"]]
        if model:
            rows = [r for r in rows if self._seen_on_model(r["root_cause"], model)]
        rows = rows[:limit]
        if not rows:
            return "SIM: no entries yet."
        lines = ["SIM (root cause | edits | observed failures | last verdict | last edit):"]
        for r in rows:
            lines.append(
                f"- {r['root_cause']} | {r['edits']}e | {r['observed']}o | "
                f"{r['last_verdict']} | {r['last_edit'][:80]}"
            )
        return "\n".join(lines)

    def _seen_on_model(self, root_cause: str, model: str) -> bool:
        entry = self.entries.get(root_cause) or {}
        for a in entry.get("attempts") or []:
            if model in ((a.get("provenance") or {}).get("models") or []):
                return True
        return False

    def stats(self) -> dict[str, int]:
        return {
            "problems": len(self.entries),
            "edits": sum(1 for e in self.entries.values() for a in e["attempts"] if a["kind"] == "edit"),
            "observed": sum(
                1 for e in self.entries.values() for a in e["attempts"] if a["kind"] == "observed"
            ),
        }

    # -- evidence ------------------------------------------------------------
    def evidence(self, root_cause: str, *, model: str = "") -> dict[str, Any]:
        """Before/after counts for every edit of one root cause.

        This is the "observed outcome" of the paper, computed from the ledger
        instead of written by hand: for each edit, how many failures of this
        root cause were observed before it, and how many after it. Task ids are
        kept so any claim can be checked against `meshctl state <id>`.
        """
        entry = self.entries.get(root_cause) or {}
        attempts = entry.get("attempts") or []
        observed = [
            a
            for a in attempts
            if a["kind"] == "observed"
            and (not model or model in ((a.get("provenance") or {}).get("models") or []))
        ]
        edits = [a for a in attempts if a["kind"] == "edit"]
        runs = [r for r in self.runs if not model or model in (r.get("models") or [])]
        rows = []
        for edit in edits:
            edited_at = _dt(edit["at"])
            failures_before = [o for o in observed if _dt(o["at"]) < edited_at]
            failures_after = [o for o in observed if _dt(o["at"]) >= edited_at]
            runs_before = [r for r in runs if _dt(r["at"]) < edited_at]
            runs_after = [r for r in runs if _dt(r["at"]) >= edited_at]
            if not runs_after:
                suggested = "unknown"  # nothing ran since the edit: no evidence yet
            elif not failures_after:
                suggested = "retain" if len(runs_after) >= 5 else "unknown"
            else:
                rate_before = len(failures_before) / max(len(runs_before), 1)
                rate_after = len(failures_after) / len(runs_after)
                suggested = "retain" if rate_after < rate_before / 2 else "revise"
            rows.append(
                {
                    "at": edit["at"],
                    "component": edit["component"],
                    "change": edit["change"],
                    "recorded_verdict": edit.get("verdict", "unknown"),
                    "failures_before": len(failures_before),
                    "failures_after": len(failures_after),
                    "runs_before": len(runs_before),
                    "runs_after": len(runs_after),
                    "before_tasks": [o.get("task_id") for o in failures_before[-3:]],
                    "after_tasks": [o.get("task_id") for o in failures_after[:3]],
                    "suggested_verdict": suggested,
                    "prediction": edit.get("prediction", ""),
                }
            )
        return {
            "root_cause": root_cause,
            "observed_total": len(observed),
            "edits": rows,
        }

    def success_rate(self, *, model: str = "") -> dict[str, Any]:
        """Measured success rate over all recorded runs (the automatic signal)."""
        runs = [r for r in self.runs if not model or model in (r.get("models") or [])]
        done = sum(1 for r in runs if r.get("outcome") == "done")
        failed = sum(1 for r in runs if r.get("outcome") != "done")
        return {
            "runs": len(runs),
            "done": done,
            "failed": failed,
            "rate": (done / len(runs)) if runs else None,
        }

    def apply_verdicts(self, *, dry_run: bool = False) -> list[dict[str, Any]]:
        """Write the ledger-derived verdict into the last edit of each problem.

        The success rate is measured, so the verdict does not have to be typed by
        hand: `unknown` while there is no exposure, `retain` when the cause stops
        appearing, `revise` when it merely becomes rarer. Returns the changes.
        """
        changes: list[dict[str, Any]] = []
        for root, entry in self.entries.items():
            rows = self.evidence(root)["edits"]
            if not rows:
                continue
            last = rows[-1]
            suggested = last["suggested_verdict"]
            if suggested in ("unknown", "-") or suggested == last["recorded_verdict"]:
                continue
            changes.append(
                {
                    "root_cause": root,
                    "from": last["recorded_verdict"],
                    "to": suggested,
                    "runs_after": last["runs_after"],
                    "failures_after": last["failures_after"],
                }
            )
            if dry_run:
                continue
            edits = [a for a in entry["attempts"] if a["kind"] == "edit"]
            edits[-1]["verdict"] = suggested
            edits[-1]["verdict_source"] = "ledger"
            edits[-1]["verdict_at"] = _now()
        return changes

    def evidence_table(self, *, model: str = "") -> list[dict[str, Any]]:
        rows = []
        for root in self.problems():
            ev = self.evidence(root["root_cause"], model=model)
            if not ev["edits"] and not ev["observed_total"]:
                continue
            last = ev["edits"][-1] if ev["edits"] else None
            rows.append(
                {
                    "root_cause": root["root_cause"],
                    "failures": ev["observed_total"],
                    "edits": len(ev["edits"]),
                    "last_at": last["at"] if last else "",
                    "failures_after": last["failures_after"] if last else None,
                    "runs_after": last["runs_after"] if last else None,
                    "suggested": last["suggested_verdict"] if last else "-",
                    "recorded": last["recorded_verdict"] if last else "-",
                    "after_tasks": last["after_tasks"] if last else [],
                }
            )
        return rows


def default_path(experience_store_path: str | Path) -> Path:
    """SIM lives next to the experience store (`data/sim.json`)."""
    return Path(experience_store_path).parent / "sim.json"
