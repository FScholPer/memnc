"""Pure state-machine logic for the orchestrator.

No I/O, no NATS, no models: everything here is a deterministic function of
the current state plus an event, which makes the workflow trivially testable.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from .schema import TERMINAL_STATES, Role, TaskState

EventType = Literal[
    "start",
    "result",
    "failure",
    "timeout",
    "cancel",
    "human_decision",
    "ask",
    "answer",
]
ActionType = Literal["dispatch", "finish", "escalate", "cancel", "schedule", "park", "ask"]

# P5.1: the state each role serves. A reaped claim returns the task to the
# state its dead role was working on, so the same role can claim it again.
ROLE_STATE: dict[Role, TaskState] = {
    Role.PLANNER: TaskState.PLANNING,
    Role.CODER: TaskState.CODING,
    Role.CRITIC: TaskState.CRITIQUE,
}
STATE_ROLE: dict[TaskState, Role] = {state: role for role, state in ROLE_STATE.items()}


def role_for_state(state: TaskState) -> Role | None:
    """Role that serves ``state`` (None for states no single role owns)."""
    return STATE_ROLE.get(state)


@dataclass(frozen=True)
class Event:
    type: EventType
    ok: bool = True
    approved: bool | None = None
    reason: str = ""
    result_id: str | None = None
    role: Role | None = None  # ask/answer: which role asked or is resumed
    # DAG scheduler hints. ``all_steps_done`` advances CODING -> CRITIQUE;
    # ``exhausted`` stops re-auctioning a failed step and fails the task.
    all_steps_done: bool = False
    exhausted: bool = False


@dataclass(frozen=True)
class Action:
    type: ActionType
    role: Role | None = None
    reason: str = ""


def done_block_reason(snapshot: Any) -> str:
    """15.4.5: reason a DONE transition must be refused, or "" if allowed.

    Reads only the snapshot (no settings, no I/O) so callers on both sides
    of the pipeline can consult it before applying a ``finish`` action.
    """
    if getattr(snapshot, "completed_commands", None) or getattr(
        snapshot, "completed_tool_calls", None
    ):
        return ""
    return "structurally rejected: no executed commands or tool calls"


@dataclass(frozen=True)
class Transition:
    state: TaskState
    actions: tuple[Action, ...] = ()
    attempt_delta: int = 0
    attempt_reset: bool = False
    revision_delta: int = 0


def _retry_or_fail(
    state: TaskState,
    role: Role,
    attempt: int,
    max_attempts: int,
    reason: str,
) -> Transition:
    if attempt + 1 < max_attempts:
        return Transition(
            state,
            (Action("dispatch", role, reason="retry"),),
            attempt_delta=1,
        )
    return Transition(
        TaskState.FAILED,
        (Action("escalate", reason=reason or f"{role.value} exhausted retries"),),
    )


_FAILURE_EVENTS = ("result", "failure", "timeout")


@dataclass(frozen=True)
class _Limits:
    attempt: int
    revisions: int
    max_attempts: int
    max_revisions: int
    self_assign: bool
    gate: str


Handler = Callable[[Event, _Limits], Transition | None]


def _ask(state: TaskState, event: Event) -> Transition:
    # An agent asked a clarifying question: park in WAIT_INPUT until a human
    # answers (Event("answer")), regardless of the current pipeline stage.
    if state is TaskState.WAIT_INPUT:
        return Transition(state)
    return Transition(
        TaskState.WAIT_INPUT,
        (Action("ask", role=event.role, reason=event.reason),),
        attempt_reset=True,
    )


def _wait_input(event: Event, lim: _Limits) -> Transition | None:
    if event.type != "answer":
        return None
    role = event.role or Role.PLANNER
    return Transition(ROLE_STATE[role], (Action("dispatch", role),), attempt_reset=True)


def _received(event: Event, lim: _Limits) -> Transition | None:
    if event.type != "start":
        return None
    return Transition(TaskState.PLANNING, (Action("dispatch", Role.PLANNER),))


def _planning(event: Event, lim: _Limits) -> Transition | None:
    if event.type == "result" and event.ok:
        if lim.self_assign:
            return Transition(
                TaskState.CODING,
                (Action("schedule", reason="dag"),),
                attempt_reset=True,
            )
        return Transition(
            TaskState.CODING,
            (Action("dispatch", Role.CODER),),
            attempt_reset=True,
        )
    if event.type in _FAILURE_EVENTS:
        return _retry_or_fail(
            TaskState.PLANNING, Role.PLANNER, lim.attempt, lim.max_attempts, event.reason
        )
    return None


def _coding(event: Event, lim: _Limits) -> Transition | None:
    if lim.self_assign:
        return _coding_self_assign(event)
    if event.type == "result" and event.ok:
        return Transition(
            TaskState.CRITIQUE,
            (Action("dispatch", Role.CRITIC),),
            attempt_reset=True,
        )
    if event.type in _FAILURE_EVENTS:
        return _retry_or_fail(
            TaskState.CODING, Role.CODER, lim.attempt, lim.max_attempts, event.reason
        )
    return None


def _coding_self_assign(event: Event) -> Transition | None:
    if event.type == "result" and event.ok:
        if event.all_steps_done:
            return Transition(
                TaskState.CRITIQUE,
                (Action("dispatch", Role.CRITIC),),
                attempt_reset=True,
            )
        return Transition(TaskState.CODING, (Action("schedule"),))
    if event.type in _FAILURE_EVENTS:
        if event.exhausted:
            return Transition(
                TaskState.FAILED,
                (Action("escalate", reason=event.reason or "step failed"),),
            )
        return Transition(TaskState.CODING, (Action("schedule"),))
    return None


def _revise(event: Event, lim: _Limits) -> Transition | None:
    if event.type != "start":
        return None
    if lim.self_assign:
        return Transition(
            TaskState.CODING,
            (Action("schedule", reason="revision"),),
            attempt_reset=True,
        )
    return Transition(
        TaskState.CODING,
        (Action("dispatch", Role.CODER),),
        attempt_reset=True,
    )


def _critique(event: Event, lim: _Limits) -> Transition | None:
    # T3: human decision from the parked approval gate.
    if event.type == "human_decision":
        return _human_decision(event, lim)
    if event.type == "result" and event.ok:
        return _verdict(event, lim)
    if event.type in _FAILURE_EVENTS:
        return _retry_or_fail(
            TaskState.CRITIQUE, Role.CRITIC, lim.attempt, lim.max_attempts, event.reason
        )
    return None


def _human_decision(event: Event, lim: _Limits) -> Transition:
    if event.approved:
        return Transition(TaskState.DONE, (Action("finish"),))
    if lim.revisions < lim.max_revisions:
        return Transition(TaskState.REVISE, revision_delta=1, attempt_reset=True)
    return Transition(
        TaskState.FAILED,
        (Action("escalate", reason="rejected at gate, max revisions reached"),),
    )


def _verdict(event: Event, lim: _Limits) -> Transition:
    approved = event.approved
    if approved is True:
        # T3 gate "always": even an approval parks for the human.
        if lim.gate == "always":
            return Transition(TaskState.CRITIQUE, (Action("park", reason="gate always"),))
        return Transition(TaskState.DONE, (Action("finish"),))
    if approved is False:
        # T3 gate "always"/"fail": a rejection parks instead of
        # auto-revising, so the human sees the verdict first.
        if lim.gate in ("always", "fail"):
            return Transition(TaskState.CRITIQUE, (Action("park", reason="critic rejected"),))
        if lim.revisions < lim.max_revisions:
            return Transition(
                TaskState.REVISE,
                revision_delta=1,
                attempt_reset=True,
            )
        return Transition(
            TaskState.FAILED,
            (Action("escalate", reason="max revisions reached"),),
        )
    return _retry_or_fail(
        TaskState.CRITIQUE,
        Role.CRITIC,
        lim.attempt,
        lim.max_attempts,
        "critic returned no verdict",
    )


_HANDLERS: dict[TaskState, Handler] = {
    TaskState.RECEIVED: _received,
    TaskState.WAIT_INPUT: _wait_input,
    TaskState.PLANNING: _planning,
    TaskState.CODING: _coding,
    TaskState.REVISE: _revise,
    TaskState.CRITIQUE: _critique,
}


def transition(
    state: TaskState,
    event: Event,
    *,
    attempt: int = 0,
    revisions: int = 0,
    max_attempts: int = 3,
    max_revisions: int = 3,
    self_assign: bool = False,
    gate: str = "never",
) -> Transition:
    """Compute the next state and the actions the runtime must perform."""

    if state in TERMINAL_STATES:
        return Transition(state)

    if event.type == "cancel":
        return Transition(
            TaskState.CANCELLED,
            (Action("cancel", reason=event.reason or "cancelled"),),
        )

    if event.type == "ask":
        return _ask(state, event)

    handler = _HANDLERS.get(state)
    if handler is not None:
        result = handler(
            event,
            _Limits(attempt, revisions, max_attempts, max_revisions, self_assign, gate),
        )
        if result is not None:
            return result
    return Transition(state)
