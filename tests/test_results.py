"""Pure result-intake rules: stale detection and the coder artifact gate."""

from memnc.results import STALE_ROLE, SUPERSEDED, artifact_gate, stale_result
from memnc.schema import Envelope, ResultPayload, Role, TaskSnapshot


def _snap(last_action):
    return TaskSnapshot(task_id="t1", trace_id="tr1", task="x", last_action=last_action)


def _env(role, correlation_id=None):
    return Envelope(
        id="e1",
        task_id="t1",
        trace_id="tr1",
        kind="result",
        role=role,
        correlation_id=correlation_id,
    )


def test_result_for_expected_role_and_command_is_current():
    snap = _snap({"role": "coder", "command_id": "c1"})
    assert stale_result(snap, _env(Role.CODER, "c1")) == ""


def test_result_from_another_role_is_stale():
    snap = _snap({"role": "coder", "command_id": "c1"})
    assert stale_result(snap, _env(Role.CRITIC, "c1")) == STALE_ROLE


def test_result_for_older_command_is_superseded():
    snap = _snap({"role": "coder", "command_id": "c2"})
    assert stale_result(snap, _env(Role.CODER, "c1")) == SUPERSEDED


def test_no_last_action_accepts_everything():
    assert stale_result(_snap(None), _env(Role.CRITIC, "c9")) == ""


def test_clean_artifacts_pass_the_gate_unchanged():
    payload = ResultPayload(
        ok=True,
        artifact_sizes={"a.py": 300, "b.py": 120},
        artifact_lines={"a.py": 25, "b.py": 12},
    )
    assert artifact_gate(payload, min_lines=10, min_files=2) is payload


def test_missing_artifact_fails_the_gate():
    payload = ResultPayload(ok=True, artifact_sizes={"a.py": -1}, tool_steps=4)
    gated = artifact_gate(payload, min_lines=0, min_files=0)
    assert gated.ok is False
    assert gated.error == "claimed artifacts missing from workspace: a.py"
    assert gated.tool_steps == 4


def test_thin_file_fails_the_gate_and_missing_line_count_counts_as_zero():
    payload = ResultPayload(
        ok=True,
        artifact_sizes={"a.py": 300, "b.py": 300},
        artifact_lines={"a.py": 40},
    )
    gated = artifact_gate(payload, min_lines=5, min_files=0)
    assert gated.ok is False
    assert gated.error == "deliverables below verify_min_lines: b.py (0 lines < 5)"


def test_too_few_files_fails_the_gate():
    payload = ResultPayload(ok=True, artifact_sizes={"a.py": 300})
    gated = artifact_gate(payload, min_lines=0, min_files=2)
    assert gated.ok is False
    assert gated.error == "only 1 artifacts claimed, verify_min_files=2"
