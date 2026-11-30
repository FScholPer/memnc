"""A clarify round whose in-process deadline was lost to a restart is finished."""

from __future__ import annotations

import asyncio
import time

from memnc import clarify
from memnc.config import Settings
from memnc.orchestrator import Orchestrator
from memnc.schema import Role, TaskSnapshot, TaskState


class StoreBus:
    """The task store as a restarted orchestrator sees it (no deadline in memory)."""

    def __init__(self, *snapshots: TaskSnapshot):
        self.store = {snap.task_id: snap for snap in snapshots}
        self.events: list[str] = []

    async def list_tasks(self):
        return list(self.store.values())

    async def get_snapshot(self, task_id):
        return self.store.get(task_id)

    async def put_snapshot(self, snapshot):
        self.store[snapshot.task_id] = snapshot

    async def emit_event(self, snapshot, event, detail=""):
        self.events.append(event)


def _open_round(task_id: str, started_ago_s: float, **fields) -> TaskSnapshot:
    return TaskSnapshot(
        task_id=task_id,
        trace_id="tr-clarify",
        task="build a thing",
        state=TaskState.WAIT_INPUT,
        question="which database?",
        question_role=Role.CODER,
        clarify_started=True,
        clarify_started_at=time.time() - started_ago_s,
        pending_consults=["planner"],
        **fields,
    )


def _expired_s() -> float:
    settings = Settings()
    return settings.clarify_timeout_s + clarify.DEADLINE_GRACE_S + 1


def test_restarted_orchestrator_resumes_an_expired_round_with_peer_answers():
    snap = _open_round("c1", _expired_s(), peer_answers={"planner": "use sqlite"})
    bus = StoreBus(snap)
    orch = Orchestrator(settings=Settings(node_name="orchestrator"), bus=bus)  # type: ignore[arg-type]

    asyncio.run(orch._sweep_clarify())

    stored = bus.store["c1"]
    assert stored.clarify_started is False
    assert stored.clarify_round == 1
    assert stored.state is TaskState.CODING
    assert stored.next_role == "coder"
    assert stored.claimable is True
    assert "use sqlite" in stored.task
    assert "clarify.resolved" in bus.events


def test_restarted_orchestrator_leaves_the_question_with_the_human_when_peers_declined():
    snap = _open_round("c2", _expired_s(), peer_answers={"planner": ""})
    bus = StoreBus(snap)
    orch = Orchestrator(settings=Settings(node_name="orchestrator"), bus=bus)  # type: ignore[arg-type]

    asyncio.run(orch._sweep_clarify())

    stored = bus.store["c2"]
    assert stored.clarify_started is False
    assert stored.state is TaskState.WAIT_INPUT
    assert stored.question == "which database?"
    assert "task.question" in bus.events


def test_sweep_leaves_a_round_that_is_still_within_its_window_alone():
    snap = _open_round("c3", 5.0, peer_answers={})
    bus = StoreBus(snap)
    orch = Orchestrator(settings=Settings(node_name="orchestrator"), bus=bus)  # type: ignore[arg-type]

    asyncio.run(orch._sweep_clarify())

    stored = bus.store["c3"]
    assert stored.clarify_started is True
    assert stored.clarify_round == 0
    assert bus.events == []
