"""Steering brief: the digest must be stable and must not invent attention."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from memnc.schema import TaskSnapshot, TaskState
from memnc.steer import render, summarize


def _snap(task_id: str, state: TaskState, age_minutes: int) -> TaskSnapshot:
    snap = TaskSnapshot(task_id=task_id, trace_id="t-" + task_id, task="do something")
    snap.state = state
    snap.updated_at = (datetime.now(UTC) - timedelta(minutes=age_minutes)).isoformat()
    return snap


class _Entry:
    def __init__(self, id: str, status: str, attempts: int) -> None:
        self.id = id
        self.status = status
        self.attempts = attempts


def test_healthy_mesh_needs_no_attention():
    brief = summarize(
        [_snap("fresh", TaskState.CODING, 2)],
        [_Entry("b-1", "done", 0)],
        driver="active",
    )
    assert brief.needs_attention is False
    assert brief.active == 1
    assert brief.stuck == []


def test_stuck_waiting_and_exhausted_are_reported():
    brief = summarize(
        [
            _snap("aaaaaaaaaaaaaaaaaaaa", TaskState.WAIT_INPUT, 1),
            _snap("bbbbbbbbbbbbbbbbbbbb", TaskState.CODING, 45),
        ],
        [_Entry("b-9", "failed", 3), _Entry("b-8", "failed", 1)],
        driver="active",
    )
    assert brief.needs_attention is True
    assert brief.wait_input == ["aaaaaaaaaaaa"]
    assert brief.stuck == ["bbbbbbbbbbbb:CODING"]
    assert brief.exhausted == ["b-9"]


def test_render_is_stable_for_the_same_situation():
    def build() -> str:
        return render(
            summarize([_snap("cccccccccccccccccccc", TaskState.PLANNING, 1)], [], driver="active")
        )

    first, second = build(), build()
    assert first == second
    assert "active=1" in first
    assert "T" not in first  # no timestamps: a monitor must not fire on time alone


class _Request:
    def __init__(self, action: str, model: str, status: str = "pending") -> None:
        self.action = action
        self.model = model
        self.status = status


def test_fanout_parent_waiting_for_subtasks_is_not_stuck():
    parent = _snap("dddddddddddddddddddd", TaskState.CODING, 90)
    parent.self_assign = True
    parent.last_action = {"role": "fanout-wait"}
    brief = summarize([parent], [], driver="active")
    assert brief.stuck == []
    assert brief.fanout_wait == 1
    assert "fanout_wait=1" in render(brief)


def test_pending_approvals_are_surfaced_and_need_attention():
    brief = summarize(
        [],
        [],
        approval_requests=[_Request("retire", "qwen2.5-coder:7b")],
        driver="active",
    )
    assert brief.needs_attention is True
    assert "approvals=1 retire:qwen2.5-coder:7b" in render(brief)


def test_decided_requests_do_not_raise_attention():
    brief = summarize(
        [],
        [],
        approval_requests=[_Request("retire", "qwen2.5-coder:7b", status="approved")],
        driver="active",
    )
    assert brief.needs_attention is False


def test_dead_mesh_is_reported_without_traceback():
    brief = summarize([], [], driver="inactive", mesh_up=False)
    assert brief.needs_attention is True
    assert render(brief) == "mesh=down\ndriver=inactive"
