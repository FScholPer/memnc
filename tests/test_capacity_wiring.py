"""T6.8 wiring: step results feed the capacity profile; routing reads it (plan §6.5).

Every test runs with capacity_routing off unless it says otherwise, so the
default path stays the behaviour the rest of the suite already pins.
"""

from __future__ import annotations

import asyncio
import json

from test_m10 import FakeBus, _FakeMsg, _result_envelope

from memnc.capacity import Phase, Profile
from memnc.config import Settings
from memnc.fsm import Event
from memnc.orchestrator import Orchestrator
from memnc.schema import (
    CriticOutput,
    PlannerOutput,
    ResultPayload,
    Role,
    TaskSnapshot,
    TaskState,
)


class CapacityBus(FakeBus):
    """FakeBus with an in-memory capacity store and a silent publish."""

    def __init__(self):
        super().__init__()
        self.capacity: dict[str, Profile] = {}
        self.published: list[tuple[str, object]] = []

    async def get_capacity(self, route):
        return self.capacity.get(route)

    async def record_capacity(self, route, profile):
        self.capacity[route] = profile

    async def list_capacity(self):
        return sorted(self.capacity.values(), key=lambda p: p.route)

    async def publish_envelope(self, subject, envelope):
        self.published.append((subject, envelope))


def _orchestrator(**settings) -> tuple[Orchestrator, CapacityBus]:
    orchestrator = Orchestrator(Settings(**settings))
    bus = CapacityBus()
    orchestrator.bus = bus  # type: ignore[assignment]
    return orchestrator, bus


def _snapshot(task_id: str, state: TaskState = TaskState.PLANNING) -> TaskSnapshot:
    return TaskSnapshot(task_id=task_id, trace_id="trace-1", task="do it", state=state)


def _deliver(orchestrator: Orchestrator, bus: CapacityBus, envelope) -> None:
    msg = _FakeMsg(json.dumps(envelope.model_dump()).encode())
    asyncio.run(orchestrator._handle_result(msg))


def test_flag_off_records_nothing():
    orchestrator, bus = _orchestrator()
    snapshot = _snapshot("cap-off-1")
    bus.snapshots[snapshot.task_id] = snapshot
    envelope = _result_envelope(snapshot.task_id, role=Role.PLANNER)
    envelope.payload = ResultPayload(ok=True, output={}, model="llama3.2:3b").model_dump()
    _deliver(orchestrator, bus, envelope)
    assert bus.capacity == {}


def test_flag_on_records_one_success_for_the_route():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    snapshot = _snapshot("cap-on-1")
    bus.snapshots[snapshot.task_id] = snapshot
    envelope = _result_envelope(snapshot.task_id, role=Role.PLANNER)
    envelope.payload = ResultPayload(ok=True, output={}, model="llama3.2:3b").model_dump()
    _deliver(orchestrator, bus, envelope)
    profile = bus.capacity["node-a:llama3.2:3b"]
    assert profile.seen == 1
    assert profile.trials == 1.0 and profile.successes == 1.0


def test_flag_on_records_a_failed_step_as_a_failure():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    snapshot = _snapshot("cap-on-2", state=TaskState.CODING)
    bus.snapshots[snapshot.task_id] = snapshot
    envelope = _result_envelope(snapshot.task_id, role=Role.CODER)
    envelope.payload = ResultPayload(ok=False, error="ReadTimeout", model="qwen2.5:7b").model_dump()
    _deliver(orchestrator, bus, envelope)
    profile = bus.capacity["node-a:qwen2.5:7b"]
    assert profile.seen == 1
    assert profile.successes == 0.0


def test_critic_rejection_counts_as_a_failed_step():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    snapshot = _snapshot("cap-on-3", state=TaskState.CRITIQUE)
    bus.snapshots[snapshot.task_id] = snapshot
    envelope = _result_envelope(snapshot.task_id, role=Role.CRITIC)
    envelope.payload = ResultPayload(
        ok=True,
        output=CriticOutput(approved=False, summary="no").model_dump(),
        model="llama3.1:8b",
    ).model_dump()
    _deliver(orchestrator, bus, envelope)
    profile = bus.capacity["node-a:llama3.1:8b"]
    assert profile.seen == 1 and profile.successes == 0.0


def test_clarifying_question_is_not_recorded_as_a_success():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    snapshot = _snapshot("cap-on-ask")
    bus.snapshots[snapshot.task_id] = snapshot
    envelope = _result_envelope(snapshot.task_id, role=Role.PLANNER)
    envelope.payload = ResultPayload(
        ok=True,
        output=PlannerOutput(question="which database?").model_dump(),
        model="llama3.2:3b",
    ).model_dump()
    _deliver(orchestrator, bus, envelope)
    assert snapshot.state is TaskState.WAIT_INPUT
    assert bus.capacity == {}


def test_result_without_model_records_nothing():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    snapshot = _snapshot("cap-on-4")
    bus.snapshots[snapshot.task_id] = snapshot
    _deliver(orchestrator, bus, _result_envelope(snapshot.task_id, role=Role.PLANNER))
    assert bus.capacity == {}


def test_twenty_clean_steps_promote_the_route_through_storage():
    orchestrator, bus = _orchestrator(capacity_routing=True)
    envelope = _result_envelope("cap-on-5", role=Role.PLANNER)
    payload = ResultPayload(ok=True, output={}, model="m-x")
    for _ in range(20):
        asyncio.run(orchestrator._record_capacity(envelope, payload, Event("result")))
    profile = bus.capacity["node-a:m-x"]
    assert profile.seen == 20
    assert profile.phase is Phase.PROVEN
