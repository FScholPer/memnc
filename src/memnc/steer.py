"""Steering brief: the deterministic state digest a supervisor acts on.

This is the mesh-side half of steering. It answers four questions and nothing
else, in a form that only changes when the *situation* changes:

* is the mesh up and is the driver running?
* which tasks wait for a human answer?
* which tasks have made no progress for longer than ``STUCK_AFTER``?
* which backlog entries have burned their retry budget?

Ages are bucketed, not printed: a cron job uses the rendered text as a change
detector, so a timestamp would make every tick look different.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .schema import TaskSnapshot, TaskState

ACTIVE_STATES = {
    TaskState.RECEIVED,
    TaskState.PLANNING,
    TaskState.CODING,
    TaskState.CRITIQUE,
    TaskState.REVISE,
}
STUCK_AFTER = timedelta(minutes=20)
MAX_ATTEMPTS = 3


def parse_ts(value: object) -> datetime:
    """Parse both timestamp formats the mesh writes (``Z`` and ``+00:00``)."""
    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


@dataclass
class Brief:
    mesh_up: bool
    driver: str
    active: int = 0
    wait_input: list[str] = field(default_factory=list)
    stuck: list[str] = field(default_factory=list)
    exhausted: list[str] = field(default_factory=list)
    approvals: list[str] = field(default_factory=list)
    fanout_wait: int = 0

    @property
    def needs_attention(self) -> bool:
        return bool(self.wait_input or self.stuck or self.exhausted or self.approvals) or (
            not self.mesh_up or self.driver != "active"
        )


def _is_fanout_wait(snap: TaskSnapshot) -> bool:
    action = getattr(snap, "last_action", None) or {}
    return bool(getattr(snap, "self_assign", False)) and action.get("role") == "fanout-wait"


def summarize(
    snapshots: Iterable[TaskSnapshot],
    backlog: Iterable[Any],
    *,
    approval_requests: Iterable[Any] = (),
    driver: str,
    now: datetime | None = None,
    mesh_up: bool = True,
) -> Brief:
    """Pure state -> brief mapping (no I/O, so it is unit-testable)."""
    now = now or datetime.now(UTC)
    brief = Brief(mesh_up=mesh_up, driver=driver)
    for snap in snapshots:
        if snap.state is TaskState.WAIT_INPUT:
            brief.wait_input.append(snap.task_id[:12])
        if snap.state in ACTIVE_STATES:
            brief.active += 1
            # A fanout parent parks in CODING on purpose while its subtasks run;
            # the claim reaper skips it too. Counting it as stuck was a false
            # alarm: its children were alive and progressing.
            if _is_fanout_wait(snap):
                brief.fanout_wait += 1
            elif now - parse_ts(snap.updated_at) > STUCK_AFTER:
                brief.stuck.append(f"{snap.task_id[:12]}:{snap.state.value}")
    for entry in backlog:
        status = getattr(entry, "status", "")
        attempts = getattr(entry, "attempts", 0)
        if status == "failed" and attempts >= MAX_ATTEMPTS:
            brief.exhausted.append(getattr(entry, "id", "?"))
    for request in approval_requests:
        if getattr(request, "status", "") == "pending":
            brief.approvals.append(f"{getattr(request, 'action', '?')}:{getattr(request, 'model', '?')}")
    brief.wait_input.sort()
    brief.stuck.sort()
    brief.exhausted.sort()
    return brief


def render(brief: Brief) -> str:
    """Stable text form: identical situation -> identical bytes."""
    if not brief.mesh_up:
        return f"mesh=down\ndriver={brief.driver}"
    return "\n".join(
        [
            f"mesh=up driver={brief.driver} active={brief.active}",
            "wait_input=" + (",".join(brief.wait_input) or "-"),
            f"fanout_wait={brief.fanout_wait}",
            "stuck=" + (",".join(brief.stuck) or "-"),
            "backlog_exhausted=" + (",".join(brief.exhausted[:8]) or "-"),
            "approvals="
            + (
                f"{len(brief.approvals)} " + ",".join(sorted(set(brief.approvals))[:4])
                if brief.approvals
                else "-"
            ),
        ]
    )


def driver_state() -> str:
    """systemd state of the backlog driver on this host."""
    import subprocess

    out = subprocess.run(
        ["systemctl", "--user", "is-active", "memnc-backlog-driver"],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or "unknown"


async def collect(settings) -> Brief:
    """Read the mesh state and build the brief (never raises on a dead bus)."""
    from .backlog import BacklogStore
    from .bus import Bus

    driver = driver_state()
    bus = Bus(settings)
    try:
        await bus.connect(attempts=2)
    except Exception:  # noqa: BLE001 - a dead mesh is a valid brief
        return Brief(mesh_up=False, driver=driver)

    try:
        snapshots: list[TaskSnapshot] = []
        for key in list(await bus.kv.keys()):
            if not str(key).startswith("task."):
                continue
            entry = await bus.kv.get(key)
            try:
                snapshots.append(TaskSnapshot.model_validate_json(entry.value))
            except Exception:  # noqa: BLE001 - foreign payload in the bucket
                continue
        backlog = await BacklogStore(bus.js).list()
        requests = await bus.list_model_requests()
    finally:
        await bus.close()
    return summarize(snapshots, backlog, approval_requests=requests, driver=driver)
