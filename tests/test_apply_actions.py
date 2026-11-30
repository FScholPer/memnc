"""Action handling in Orchestrator._apply: park, ask and cancel (no test covered them)."""

import asyncio

from test_m10 import FakeBus

from memnc.config import Settings
from memnc.fsm import Event
from memnc.orchestrator import Orchestrator
from memnc.schema import Role, TaskSnapshot, TaskState


def _run(state, event):
    bus = FakeBus()
    orch = Orchestrator(settings=Settings(), bus=bus)
    snap = TaskSnapshot(task_id="t1", trace_id="tr1", task="do it", state=state)
    bus.snapshots["t1"] = snap
    asyncio.run(orch._apply(snap, event))
    return bus, bus.snapshots["t1"]


def test_cancel_moves_task_to_cancelled_and_emits_event():
    bus, snap = _run(TaskState.CODING, Event("cancel", reason="user stop"))
    assert snap.state is TaskState.CANCELLED
    assert ("task.cancelled", "user stop") in bus.events


def test_ask_parks_in_wait_input_with_the_question():
    bus, snap = _run(TaskState.CODING, Event("ask", reason="which db?", role=Role.CODER))
    assert snap.state is TaskState.WAIT_INPUT
    assert snap.question == "which db?"
    assert snap.question_role is Role.CODER
    assert any(name == "task.question" for name, _ in bus.events)


def test_rejected_verdict_at_always_gate_parks_for_a_human():
    bus = FakeBus()
    orch = Orchestrator(settings=Settings(done_requires_activity=False), bus=bus)
    snap = TaskSnapshot(task_id="t1", trace_id="tr1", task="do it", state=TaskState.CRITIQUE)
    snap.gate = "always"
    bus.snapshots["t1"] = snap
    asyncio.run(orch._apply(snap, Event("result", ok=True, approved=False)))
    assert snap.needs_human is True
    assert snap.state is TaskState.CRITIQUE
    parked = [detail for name, detail in bus.events if name == "task.parked"]
    assert parked and parked[0].startswith("critic rejected; critic rejected")
