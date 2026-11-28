"""Tests for the Self-Improvement Memory (src/memnc/sim.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

from memnc.observations import TaskObservation
from memnc.sim import SimStore, classify, default_path


def _obs(
    task_id: str,
    error: str | None,
    *,
    outcome: str = "failed",
    route=None,
    at: str | None = None,
) -> TaskObservation:
    observation = TaskObservation(
        task_id=task_id,
        trace_id="t-" + task_id,
        task="do something",
        outcome=outcome,
        route=route or {"planner": "node-a:qwen36-a3b-32k"},
        error=error,
    )
    if at:
        observation.observed_at = at
    return observation


def test_classify_known_errors():
    assert classify("agent error: tool step limit (24) exceeded") == "agent-overexploration"
    assert classify("backend returned an empty answer (finish_reason='length')") == "output-truncation"
    assert classify("All connection attempts failed") == "inference-unreachable"
    assert classify("agent error: max revisions reached") == "critic-rejection-loop"
    assert classify(None, outcome="done") is None


def test_classify_merges_errors_that_differ_only_in_ids_and_paths():
    a = classify("deliverables below verify_min_lines: hello2.py 1 < 3")
    b = classify("deliverables below verify_min_lines: hello3.py 1 < 3")
    assert a == b


def test_observe_is_idempotent_per_task(tmp_path: Path):
    store = SimStore.load(tmp_path / "sim.json")
    obs = _obs("t1", "tool step limit (12) exceeded")
    root = store.observe(obs)
    store.observe(obs)
    assert root == "agent-overexploration"
    entry = store.show(root)
    assert sum(1 for a in entry["attempts"] if a["kind"] == "observed") == 1


def test_successful_tasks_are_not_recorded(tmp_path: Path):
    store = SimStore.load(tmp_path / "sim.json")
    assert store.observe(_obs("t1", None, outcome="done")) is None
    assert store.entries == {}


def test_record_edit_keeps_history_and_rejects_bad_verdict(tmp_path: Path):
    store = SimStore.load(tmp_path / "sim.json")
    store.record_edit(
        "output-truncation", component="limit", change="4096 -> 8192",
        rationale="answers were cut mid-JSON", prediction="no length failures", verdict="retain",
    )
    store.record_edit(
        "output-truncation", component="limit", change="8192 -> 12288",
        rationale="still truncating long files", verdict="revise",
    )
    entry = store.show("output-truncation")
    assert [a["verdict"] for a in entry["attempts"]] == ["retain", "revise"]
    with pytest.raises(ValueError):
        store.record_edit("output-truncation", component="limit", change="x",
                          rationale="y", verdict="maybe")


def test_save_load_roundtrip_and_digest(tmp_path: Path):
    path = tmp_path / "sim.json"
    store = SimStore.load(path)
    store.record_edit("claim-starvation", component="gate", change="gate off",
                      rationale="deadlock", verdict="retain")
    store.observe(_obs("t1", "nats: no responders available for request"))
    store.save()

    again = SimStore.load(path)
    assert again.stats()["edits"] == 1
    assert again.stats()["observed"] == 1
    digest = again.digest()
    assert "claim-starvation" in digest and "nats-no-responders" in digest


def test_digest_filters_by_model(tmp_path: Path):
    store = SimStore.load(tmp_path / "sim.json")
    # same root cause, different serving models
    store.observe(TaskObservation(
        task_id="t-qa", trace_id="tr-qa", task="plan work", outcome="failed",
        error="All connection attempts failed",
        route={"planner": "node-a:qwen36-a3b-32k"}))
    store.observe(TaskObservation(
        task_id="t-qb", trace_id="tr-qb", task="plan work", outcome="failed",
        error="All connection attempts failed",
        route={"planner": "node-c:bonsai25-27b"}))

    only_qwen = store.digest(model="qwen36-a3b-32k")
    only_bonsai = store.digest(model="bonsai25-27b")
    assert "inference-unreachable" in only_qwen
    assert "inference-unreachable" in only_bonsai
    # a model with no failures of its own yields the empty marker
    assert store.digest(model="nonexistent-model") == "SIM: no entries yet."
    # no filter -> everything
    assert store.digest() != "SIM: no entries yet."


def test_default_path_sits_next_to_experience_store():
    assert default_path("/repo/data/experience.json") == Path("/repo/data/sim.json")

def test_success_rate_counts_runs_not_failures(tmp_path):
    store = SimStore.load(tmp_path / "sim.json")
    store.observe(_obs("t1", None, outcome="done"))
    store.observe(_obs("t2", None, outcome="done"))
    store.observe(_obs("t3", "tool step limit (24) exceeded"))
    rate = store.success_rate()
    assert rate == {"runs": 3, "done": 2, "failed": 1, "rate": pytest.approx(2 / 3)}


def test_evidence_is_unknown_without_runs_after_the_edit(tmp_path):
    store = SimStore.load(tmp_path / "sim.json")
    store.observe(_obs("t1", "tool step limit (12) exceeded", at="2026-01-01T00:00:00Z"))
    store.record_edit(
        "agent-overexploration", component="limit", change="12 -> 24",
        rationale="cut off while progressing", prediction="fewer limit failures",
        at="2026-01-01T00:00:10Z",
    )
    row = store.evidence("agent-overexploration")["edits"][-1]
    assert row["runs_after"] == 0
    assert row["failures_after"] == 0
    assert row["suggested_verdict"] == "unknown"
    # an unknown suggestion must never overwrite a recorded verdict
    assert store.apply_verdicts() == []


def test_apply_verdicts_retains_after_five_clean_runs(tmp_path):
    store = SimStore.load(tmp_path / "sim.json")
    store.observe(_obs("bad", "finish_reason='length'", at="2026-01-01T00:00:00Z"))
    store.record_edit(
        "output-truncation", component="limit", change="4096 -> 8192",
        rationale="answers cut mid-JSON", prediction="no length failures", verdict="unknown",
        at="2026-01-01T00:00:10Z",
    )
    for i in range(5):
        store.observe(_obs(f"ok-{i}", None, outcome="done", at=f"2026-01-01T00:00:{20 + i}Z"))

    changes = store.apply_verdicts()
    assert changes and changes[0]["to"] == "retain"
    edits = [a for a in store.show("output-truncation")["attempts"] if a["kind"] == "edit"]
    assert edits[-1]["verdict"] == "retain"
    assert edits[-1]["verdict_source"] == "ledger"
