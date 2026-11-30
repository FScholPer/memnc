"""T6.8 wiring: step results feed the capacity profile; routing reads it (plan §6.5).

Every test runs with capacity_routing off unless it says otherwise, so the
default path stays the behaviour the rest of the suite already pins.
"""

from __future__ import annotations

import asyncio
import json
import random
import time

from test_m10 import FakeBus, _FakeMsg, _result_envelope

import memnc.orchestrator as orchestrator_module
from memnc.capacity import Phase, Profile
from memnc.config import Settings
from memnc.fsm import Event
from memnc.orchestrator import Orchestrator
from memnc.schema import (
    CriticOutput,
    ModelReputation,
    NodeInfo,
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


def _strong(route: str) -> Profile:
    """A proven route with 20 of 20 passes, stamped now so no decay applies."""
    return Profile(
        route=route,
        phase=Phase.PROVEN,
        seen=20,
        trials=20.0,
        successes=20.0,
        updated_at=time.time(),
    )


class RoutingBus(CapacityBus):
    def __init__(self, nodes=(), reps=()):
        super().__init__()
        self.nodes = list(nodes)
        self.reps = list(reps)

    async def list_nodes(self):
        return self.nodes

    async def list_reputation(self):
        return self.reps


def _nodes() -> list[NodeInfo]:
    # n2 is listed first on purpose: without capacity routing the first
    # alternative is m-c, a never-seen candidate.
    return [
        NodeInfo(node_id="n2", roles=["coder"], models=["m-c"]),
        NodeInfo(node_id="n1", roles=["coder", "planner"], models=["m-a", "m-b"]),
    ]


def _pin_rng(monkeypatch) -> None:
    monkeypatch.setattr(orchestrator_module, "_route_rng", lambda: random.Random(0))


def _rotation_payload(model: str) -> ResultPayload:
    return ResultPayload(ok=False, error="500 Internal Server Error", model=model)


def test_rotation_flag_off_keeps_the_first_alternative(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator()
    bus = RoutingBus(_nodes())
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-rot-off", state=TaskState.CODING)
    snapshot.route = {"coder": "n1:m-a"}
    asyncio.run(
        orchestrator._maybe_rotate_model(
            snapshot, Role.CODER, _rotation_payload("m-a"), "500 Internal Server Error"
        )
    )
    assert snapshot.model_overrides == {"coder": "m-c"}


def test_rotation_flag_on_prefers_the_proven_route(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    bus = RoutingBus(_nodes())
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-rot-on", state=TaskState.CODING)
    snapshot.route = {"coder": "n1:m-a"}
    asyncio.run(
        orchestrator._maybe_rotate_model(
            snapshot, Role.CODER, _rotation_payload("m-a"), "500 Internal Server Error"
        )
    )
    assert snapshot.model_overrides == {"coder": "m-b"}
    assert snapshot.history[-1].event == "model.rotate"


def test_rotation_may_replace_a_selected_override_but_not_a_human_one(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    bus = RoutingBus(_nodes())
    bus.capacity["n1:m-a"] = _strong("n1:m-a")
    orchestrator.bus = bus  # type: ignore[assignment]

    selected = _snapshot("cap-rot-sel", state=TaskState.CODING)
    selected.model_overrides = {"coder": "m-b"}
    selected.selected_roles = ["coder"]
    asyncio.run(
        orchestrator._maybe_rotate_model(
            selected, Role.CODER, _rotation_payload("m-b"), "500 Internal Server Error"
        )
    )
    assert selected.model_overrides == {"coder": "m-a"}
    assert selected.selected_roles == []

    human = _snapshot("cap-rot-human", state=TaskState.CODING)
    human.model_override = "human-pick"
    human.model_overrides = {"coder": "m-b"}
    human.selected_roles = ["coder"]
    asyncio.run(
        orchestrator._maybe_rotate_model(
            human, Role.CODER, _rotation_payload("m-b"), "500 Internal Server Error"
        )
    )
    assert human.model_overrides == {"coder": "m-b"}


def test_rotation_never_replaces_a_rotated_override(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    orchestrator.bus = RoutingBus(_nodes())  # type: ignore[assignment]
    snapshot = _snapshot("cap-rot-twice", state=TaskState.CODING)
    snapshot.model_overrides = {"coder": "m-c"}
    asyncio.run(
        orchestrator._maybe_rotate_model(
            snapshot, Role.CODER, _rotation_payload("m-c"), "500 Internal Server Error"
        )
    )
    assert snapshot.model_overrides == {"coder": "m-c"}


def test_suggestion_flag_on_ranks_by_capacity_not_approvals(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    bus = RoutingBus(
        _nodes(),
        reps=[ModelReputation(model="m-c", approvals=9)],
    )
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-sug-on", state=TaskState.FAILED)
    snapshot.route = {"coder": "n1:m-a"}
    asyncio.run(orchestrator._suggest_model(snapshot, "coder", "timed out"))
    assert snapshot.history[-1].detail == "coder: m-b (timeout)"


def test_suggestion_flag_off_still_ranks_by_approvals():
    orchestrator, _ = _orchestrator()
    bus = RoutingBus(_nodes(), reps=[ModelReputation(model="m-c", approvals=9)])
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-sug-off", state=TaskState.FAILED)
    snapshot.route = {"coder": "n1:m-a"}
    asyncio.run(orchestrator._suggest_model(snapshot, "coder", "timed out"))
    assert snapshot.history[-1].detail == "coder: m-c (timeout)"


def _dispatch_model(orchestrator, bus, snapshot, role: Role) -> str:
    asyncio.run(orchestrator._dispatch(snapshot, role))
    return bus.published[-1][1].payload["model_override"] or None


def test_dispatch_selects_the_proven_route_when_flag_on(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    bus = RoutingBus(_nodes())
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-dis-on", state=TaskState.CODING)
    assert _dispatch_model(orchestrator, bus, snapshot, Role.CODER) == "m-b"
    assert snapshot.model_overrides == {"coder": "m-b"}
    assert snapshot.selected_roles == ["coder"]
    assert snapshot.history[-1].event == "model.select"


def test_dispatch_flag_off_selects_nothing(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator()
    bus = RoutingBus(_nodes())
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    snapshot = _snapshot("cap-dis-off", state=TaskState.CODING)
    assert _dispatch_model(orchestrator, bus, snapshot, Role.CODER) is None
    assert snapshot.model_overrides == {}


def test_dispatch_without_a_proven_route_keeps_the_default(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    orchestrator.bus = RoutingBus(_nodes())  # type: ignore[assignment]
    snapshot = _snapshot("cap-dis-cand", state=TaskState.CODING)
    assert _dispatch_model(orchestrator, orchestrator.bus, snapshot, Role.CODER) is None
    assert snapshot.model_overrides == {}


def test_dispatch_skips_paused_nodes_and_pinned_roles(monkeypatch):
    _pin_rng(monkeypatch)
    orchestrator, _ = _orchestrator(capacity_routing=True)
    nodes = [
        NodeInfo(node_id="n2", roles=["coder"], models=["m-c"]),
        NodeInfo(node_id="n1", roles=["coder"], models=["m-b"], paused=True),
    ]
    bus = RoutingBus(nodes)
    bus.capacity["n1:m-b"] = _strong("n1:m-b")
    orchestrator.bus = bus  # type: ignore[assignment]
    paused = _snapshot("cap-dis-paused", state=TaskState.CODING)
    assert _dispatch_model(orchestrator, bus, paused, Role.CODER) is None

    bus.nodes = _nodes()
    pinned = _snapshot("cap-dis-pinned", state=TaskState.CODING)
    pinned.model_override = "human-pick"
    assert _dispatch_model(orchestrator, bus, pinned, Role.CODER) == "human-pick"
    assert pinned.model_overrides == {}
