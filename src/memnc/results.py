"""Result intake rules for the orchestrator (pure: no bus, no I/O).

Before the orchestrator acts on a result it asks two questions: is the result
still about the current command, and do a coder's claimed artifacts survive
the mechanical checks? Both are decided here from the snapshot, the envelope
and the payload alone.
"""

from __future__ import annotations

from .schema import Envelope, ResultPayload, TaskSnapshot

STALE_ROLE = "role"
SUPERSEDED = "command"


def stale_result(snapshot: TaskSnapshot, envelope: Envelope) -> str:
    """Why this result is out of date: STALE_ROLE, SUPERSEDED, or "" if current."""
    last_action = snapshot.last_action or {}
    expected_role = last_action.get("role")
    if expected_role and envelope.role and envelope.role.value != expected_role:
        return STALE_ROLE
    if (
        envelope.correlation_id
        and last_action.get("command_id")
        and envelope.correlation_id != last_action["command_id"]
    ):
        return SUPERSEDED
    return ""


def artifact_gate(payload: ResultPayload, min_lines: int, min_files: int) -> ResultPayload:
    """Fail a coder result whose claimed artifacts are missing, thin or too few.

    The worker stamps claimed-vs-existing sizes and line counts (ship-gate V2).
    A worker that does not stamp ``artifact_lines`` counts as 0 lines per file,
    so an old worker cannot smuggle stubs past the gate during a rollout.
    """
    sizes = payload.artifact_sizes or {}
    lines = payload.artifact_lines or {}
    missing = [path for path, size in sizes.items() if size < 0]
    thin = [
        f"{path} ({lines.get(path, 0)} lines < {min_lines})"
        for path in sizes
        if sizes[path] >= 0 and lines.get(path, 0) < min_lines
    ]
    too_few = min_files > 0 and len(sizes) < min_files
    if not (missing or thin or too_few):
        return payload
    reasons = []
    if missing:
        reasons.append("claimed artifacts missing from workspace: " + ", ".join(missing))
    if thin:
        reasons.append("deliverables below verify_min_lines: " + ", ".join(thin))
    if too_few:
        reasons.append(f"only {len(sizes)} artifacts claimed, verify_min_files={min_files}")
    return ResultPayload(ok=False, error="; ".join(reasons), tool_steps=payload.tool_steps)
