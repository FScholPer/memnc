"""Driver behaviour when the mesh API is not answering yet.

On 2026-11-28 the wake script started the backlog driver four seconds before the
orchestrator subscribed to its submit subject. Every claim failed with
``nats: no responders available for request`` and the driver consumed the whole
retry budget in one second: 43 backlog entries went to ``failed`` before the mesh
was even up.
"""
from __future__ import annotations

from memnc.cli import is_mesh_not_ready


def test_no_responders_is_transient():
    assert is_mesh_not_ready(RuntimeError("nats: no responders available for request"))
    assert is_mesh_not_ready(Exception("NO RESPONDERS"))


def test_other_failures_are_not_transient():
    assert not is_mesh_not_ready(RuntimeError("Permission denied"))
    assert not is_mesh_not_ready(TimeoutError("task did not start"))
    assert not is_mesh_not_ready(ValueError(""))
