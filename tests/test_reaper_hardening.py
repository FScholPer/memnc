"""Reaper hardening: one failing snapshot or pass must not stop the others."""

from __future__ import annotations

import asyncio
import time

from memnc.config import Settings
from memnc.orchestrator import Orchestrator
from memnc.schema import TaskSnapshot, TaskState


def _snapshot(task_id: str, **fields) -> TaskSnapshot:
    return TaskSnapshot(task_id=task_id, trace_id="tr-hard", task="do a thing", **fields)


class ListBus:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)
        self.events: list[tuple[str, str]] = []

    async def list_tasks(self):
        return self._snapshots

    async def get_snapshot(self, task_id):
        return next(snap for snap in self._snapshots if snap.task_id == task_id)

    async def emit_event(self, snapshot, event, detail=""):
        self.events.append((event, detail))


def _orchestrator(bus) -> Orchestrator:
    return Orchestrator(settings=Settings(node_name="orchestrator"), bus=bus)  # type: ignore[arg-type]


def test_timeout_pass_continues_after_a_failing_snapshot():
    stale = time.time() - 1000
    first = _snapshot(
        "t1",
        state=TaskState.CODING,
        last_action={"at_epoch": stale, "timeout_s": 60, "role": "coder"},
    )
    second = _snapshot(
        "t2",
        state=TaskState.CODING,
        last_action={"at_epoch": stale, "timeout_s": 60, "role": "coder"},
    )
    orch = _orchestrator(ListBus([first, second]))
    applied: list[str] = []

    async def apply(snapshot, event):
        applied.append(snapshot.task_id)
        if snapshot.task_id == "t1":
            raise RuntimeError("boom")

    orch._apply = apply  # type: ignore[method-assign]

    asyncio.run(orch._reap_timeouts())

    assert applied == ["t1", "t2"]


class StoreBus(ListBus):
    """List returns the snapshot as read; get_snapshot returns the stored one."""

    def __init__(self, listed, stored):
        super().__init__([listed])
        self._stored = stored

    async def get_snapshot(self, task_id):
        return self._stored


def _timed_out(task_id: str, **fields) -> TaskSnapshot:
    return _snapshot(
        task_id,
        state=TaskState.CODING,
        last_action={"at_epoch": time.time() - 1000, "timeout_s": 60, "role": "coder"},
        **fields,
    )


def test_timeout_is_skipped_when_the_step_moved_after_the_list_was_read():
    listed = _timed_out("m1", attempt=0)
    stored = _timed_out("m1", attempt=0)
    stored.state = TaskState.CRITIQUE  # a worker advanced it meanwhile
    stored.last_action = {"at_epoch": time.time(), "timeout_s": 60, "role": "critic"}
    orch = _orchestrator(StoreBus(listed, stored))
    applied: list[TaskSnapshot] = []

    async def apply(snapshot, event):
        applied.append(snapshot)

    orch._apply = apply  # type: ignore[method-assign]

    asyncio.run(orch._reap_timeouts())

    assert applied == []


def test_timeout_is_skipped_when_the_attempt_changed_after_the_list_was_read():
    listed = _timed_out("m2", attempt=0)
    stored = _timed_out("m2", attempt=1)
    stored.last_action = dict(listed.last_action or {})
    orch = _orchestrator(StoreBus(listed, stored))
    applied: list[TaskSnapshot] = []

    async def apply(snapshot, event):
        applied.append(snapshot)

    orch._apply = apply  # type: ignore[method-assign]

    asyncio.run(orch._reap_timeouts())

    assert applied == []


def test_timeout_applies_to_the_re_read_snapshot_when_unchanged():
    listed = _timed_out("m3", attempt=0)
    stored = _timed_out("m3", attempt=0)
    stored.last_action = dict(listed.last_action or {})
    orch = _orchestrator(StoreBus(listed, stored))
    applied: list[TaskSnapshot] = []

    async def apply(snapshot, event):
        applied.append(snapshot)

    orch._apply = apply  # type: ignore[method-assign]

    asyncio.run(orch._reap_timeouts())

    assert applied == [stored]


def test_stale_claim_pass_continues_after_a_failing_snapshot():
    class FailingReleaseBus(ListBus):
        def __init__(self, snapshots):
            super().__init__(snapshots)
            self.released: list[str] = []

        async def release_claim(self, task_id, reason, role=None):
            self.released.append(task_id)
            if task_id == "c1":
                raise RuntimeError("boom")
            return None

    claims = [
        _snapshot(
            task_id,
            state=TaskState.CODING,
            claimed_by="node-dead-coder:coder",
            claimed_at_epoch=time.time() - 3600,
        )
        for task_id in ("c1", "c2")
    ]
    bus = FailingReleaseBus(claims)
    orch = _orchestrator(bus)

    asyncio.run(orch._reap_stale_claims())

    assert bus.released == ["c1", "c2"]


def test_timeout_loop_runs_every_pass_when_one_fails(monkeypatch):
    orch = _orchestrator(ListBus([]))
    ran: list[str] = []

    async def no_sleep(_seconds):
        orch._stop.set()  # one iteration only

    async def failing_pass():
        ran.append("timeouts")
        raise RuntimeError("boom")

    def recording_pass(name):
        async def _pass():
            ran.append(name)

        return _pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    orch._reap_timeouts = failing_pass  # type: ignore[method-assign]
    orch._reap_stale_claims = recording_pass("claims")  # type: ignore[method-assign]
    orch._check_fanouts = recording_pass("fanouts")  # type: ignore[method-assign]
    orch._dispatch_claimed = recording_pass("dispatch")  # type: ignore[method-assign]

    asyncio.run(orch._timeout_loop())

    assert ran == ["timeouts", "claims", "fanouts", "dispatch"]
