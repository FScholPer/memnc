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
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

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


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class SimStore:
    """Problem-grouped memory of harness edits and their measured outcomes."""

    path: Path
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)

    # -- persistence ---------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "SimStore":
        p = Path(path)
        store = cls(path=p)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            store.entries = dict(data.get("entries") or {})
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "root_causes": ROOT_CAUSES,
            "entries": self.entries,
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
    ) -> dict[str, Any]:
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")
        entry = self._entry(root_cause, symptom)
        attempt = {
            "kind": "edit",
            "at": _now(),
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
        """Record one finished task under its root cause (idempotent by task id)."""
        root = classify(obs.error, outcome=obs.outcome)
        if root is None:
            return None
        entry = self._entry(root, symptom=(obs.error or "")[:400])
        if any(a.get("task_id") == obs.task_id for a in entry["attempts"]):
            return root
        entry["attempts"].append(
            {
                "kind": "observed",
                "at": obs.observed_at or _now(),
                "task_id": obs.task_id,
                "outcome": obs.outcome,
                "error": (obs.error or "")[:400],
                "revisions": obs.revisions,
                "critic_verdict": obs.critic_verdict,
                "provenance": {
                    "route": obs.route,
                    "models": obs.model_names(),
                    "origin_node": obs.origin_node,
                    "task": obs.task[:160],
                },
            }
        )
        return root

    def sync(self, observations: Iterable[TaskObservation]) -> dict[str, int]:
        """Fold a batch of observations in; returns per-root counts of new records."""
        added: dict[str, int] = {}
        for obs in observations:
            before = sum(len(e["attempts"]) for e in self.entries.values())
            root = self.observe(obs)
            if root:
                after = sum(len(e["attempts"]) for e in self.entries.values())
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

    def digest(self, limit: int = 12) -> str:
        """Compact block for the proposer/selector: one line per root cause."""
        rows = [r for r in self.problems() if r["edits"] or r["observed"]][:limit]
        if not rows:
            return "SIM: no entries yet."
        lines = ["SIM (root cause | edits | observed failures | last verdict | last edit):"]
        for r in rows:
            lines.append(
                f"- {r['root_cause']} | {r['edits']}e | {r['observed']}o | "
                f"{r['last_verdict']} | {r['last_edit'][:80]}"
            )
        return "\n".join(lines)

    def stats(self) -> dict[str, int]:
        return {
            "problems": len(self.entries),
            "edits": sum(1 for e in self.entries.values() for a in e["attempts"] if a["kind"] == "edit"),
            "observed": sum(
                1 for e in self.entries.values() for a in e["attempts"] if a["kind"] == "observed"
            ),
        }


def default_path(experience_store_path: str | Path) -> Path:
    """SIM lives next to the experience store (`data/sim.json`)."""
    return Path(experience_store_path).parent / "sim.json"
