"""mesh: memnc control and steering as Hermes tools.

Everything the supervising agent needs to look at and nudge the mesh lives here
instead of in loose shell scripts in the home directory:

* ``mesh_brief``      - deterministic state digest (the steering input)
* ``mesh_task``       - one task's state, route, step count and error
* ``mesh_backlog_reset`` - put a backlog entry back to planned, optionally zeroing
  its retry budget (the outage case)
* ``mesh_driver``     - status / start / stop of the backlog driver

The tools shell out to the repo's own CLI (``.venv/bin/meshctl``) so there is
exactly one implementation of every operation and this plugin cannot drift from
the mesh code. Set ``MEMNC_HOME`` when the checkout is not ``~/memnc``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

MEMNC_HOME = Path(os.environ.get("MEMNC_HOME", "~/memnc")).expanduser()

MESHCTL = MEMNC_HOME / ".venv" / "bin" / "meshctl"
TIMEOUT = 90


def _env() -> dict[str, str]:
    """Bus credentials for the operator identity, minus anything that leaks."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("NATS_")}
    env["NATS_URL"] = os.environ.get("MEMNC_NATS_URL", "nats://127.0.0.1:4222")
    env["NATS_NKEYS_SEED"] = str(MEMNC_HOME / "secrets" / "operator.nk")
    env["PYTHONPATH"] = ""
    return env


def _run(*args: str) -> tuple[int, str]:
    if not MESHCTL.exists():
        return 127, f"meshctl not found at {MESHCTL} (set MEMNC_HOME)"
    try:
        proc = subprocess.run(
            [str(MESHCTL), *args],
            cwd=str(MEMNC_HOME),
            env=_env(),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"meshctl {' '.join(args)} timed out after {TIMEOUT}s"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _ok(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def mesh_brief(args: dict, **_: object) -> str:
    """Current mesh state; identical situation yields identical text."""
    rc, out = _run("steer")
    return _ok({"ok": rc == 0, "brief": out, "exit": rc})


def mesh_tasks(args: dict, **_: object) -> str:
    """Recent tasks, newest last, optionally filtered by state."""
    rc, out = _run("tasks", "--json")
    if rc != 0:
        return _ok({"ok": False, "error": out or "meshctl tasks failed", "exit": rc})
    try:
        tasks = json.loads(out)
    except json.JSONDecodeError:
        return _ok({"ok": False, "error": "unparsable tasks output", "raw": out[:2000]})
    state = str(args.get("state", "")).upper()
    if state:
        tasks = [t for t in tasks if str(t.get("state")) == state]
    limit = int(args.get("limit", 20) or 20)
    tasks = tasks[-limit:]
    return _ok({"ok": True, "count": len(tasks), "tasks": tasks})


def mesh_approvals(args: dict, **_: object) -> str:
    """Pending model requests plus a duplicate summary (the gate's real problem)."""
    rc, out = _run("mreqs", "--json")
    if rc != 0:
        return _ok({"ok": False, "error": out or "meshctl mreqs failed", "exit": rc})
    try:
        requests = json.loads(out)
    except json.JSONDecodeError:
        return _ok({"ok": False, "error": "unparsable mreqs output", "raw": out[:2000]})
    pending = [r for r in requests if r.get("status") == "pending"]
    groups: dict[str, int] = {}
    for req in pending:
        key = f"{req.get('action')}:{req.get('model')}"
        groups[key] = groups.get(key, 0) + 1
    return _ok(
        {
            "ok": True,
            "pending": len(pending),
            "duplicates": {k: v for k, v in groups.items() if v > 1},
            "requests": pending[:25],
        }
    )


def mesh_decide(args: dict, **_: object) -> str:
    action = str(args.get("action", "")).strip()
    request_id = str(args.get("request_id", "")).strip()
    if action not in {"approve", "reject"} or not request_id:
        return _ok({"ok": False, "error": "action (approve|reject) and request_id are required"})
    cmd = ["decide", action, request_id, "--by", "hermes"]
    rc, out = _run(*cmd)
    return _ok({"ok": rc == 0, "action": action, "request_id": request_id, "output": out})


def mesh_backlog_list(args: dict, **_: object) -> str:
    rc, out = _run("backlog-list", "--json")
    if rc != 0:
        return _ok({"ok": False, "error": out or "meshctl backlog-list failed", "exit": rc})
    try:
        entries = json.loads(out)
    except json.JSONDecodeError:
        return _ok({"ok": False, "error": "unparsable backlog output", "raw": out[:2000]})
    status = str(args.get("status", "")).strip().lower()
    if status:
        entries = [e for e in entries if str(e.get("status")) == status]
    return _ok({"ok": True, "count": len(entries), "entries": entries[:60]})


def mesh_task(args: dict, **_: object) -> str:
    task_id = str(args.get("task_id", "")).strip()
    if not task_id:
        return _ok({"ok": False, "error": "task_id is required"})
    rc, out = _run("state", task_id)
    if rc != 0:
        return _ok({"ok": False, "error": out or "meshctl state failed", "exit": rc})
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return _ok({"ok": False, "error": "unparsable state output", "raw": out[:2000]})
    return _ok(
        {
            "ok": True,
            "task_id": data.get("task_id"),
            "state": data.get("state"),
            "route": data.get("route"),
            "revisions": data.get("revisions"),
            "tool_steps": len(data.get("completed_tool_calls") or []),
            "error": data.get("error"),
            "task": (data.get("task") or "")[:280],
        }
    )


def mesh_backlog_reset(args: dict, **_: object) -> str:
    backlog_id = str(args.get("backlog_id", "")).strip()
    if not backlog_id:
        return _ok({"ok": False, "error": "backlog_id is required"})
    cmd = ["backlog-reset", backlog_id]
    if args.get("reset_attempts", True):
        cmd.append("--reset-attempts")
    rc, out = _run(*cmd)
    return _ok({"ok": rc == 0, "output": out, "exit": rc})


def mesh_driver(args: dict, **_: object) -> str:
    action = str(args.get("action", "status")).strip() or "status"
    if action == "status":
        rc, out = _run("steer")
        return _ok({"ok": rc == 0, "brief": out})
    if action not in {"start", "stop", "restart"}:
        return _ok({"ok": False, "error": f"unknown action {action!r}"})
    proc = subprocess.run(
        ["systemctl", "--user", action, "memnc-backlog-driver"],
        capture_output=True,
        text=True,
        check=False,
    )
    return _ok(
        {
            "ok": proc.returncode == 0,
            "action": action,
            "output": (proc.stdout + proc.stderr).strip(),
        }
    )


SCHEMAS = {
    "mesh_brief": {
        "name": "mesh_brief",
        "description": (
            "Deterministic memnc state digest: mesh/driver state, active tasks, "
            "tasks waiting for a human answer, tasks stuck >20 min, backlog entries "
            "with an exhausted retry budget. Stable text, safe to diff between runs."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    "mesh_task": {
        "name": "mesh_task",
        "description": "State, route, tool-step count and error of one mesh task.",
        "parameters": {
            "type": "object",
            "properties": {"task_id": {"type": "string", "description": "Mesh task id"}},
            "required": ["task_id"],
        },
    },
    "mesh_backlog_reset": {
        "name": "mesh_backlog_reset",
        "description": (
            "Put a backlog entry back to planned. reset_attempts (default true) also "
            "zeroes the retry counter - without it a post-outage reset re-fails at once."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "backlog_id": {"type": "string", "description": "Backlog id (b-...)"},
                "reset_attempts": {"type": "boolean", "default": True},
            },
            "required": ["backlog_id"],
        },
    },
    "mesh_tasks": {
        "name": "mesh_tasks",
        "description": "List tasks with state, owner and age; filter by state, newest last.",
        "parameters": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "description": "e.g. CODING, FAILED, WAIT_INPUT"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    "mesh_approvals": {
        "name": "mesh_approvals",
        "description": (
            "Pending model requests (T7 gate) with a duplicate summary. Approving is a "
            "human decision: never bulk-approve, duplicates are not decisions."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    "mesh_decide": {
        "name": "mesh_decide",
        "description": "Approve or reject one model request (T7 gate).",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["approve", "reject"]},
                "request_id": {"type": "string"},
            },
            "required": ["action", "request_id"],
        },
    },
    "mesh_backlog_list": {
        "name": "mesh_backlog_list",
        "description": "Backlog entries with status, plan, attempts and mesh task id.",
        "parameters": {
            "type": "object",
            "properties": {"status": {"type": "string", "description": "e.g. planned, failed, done"}},
        },
    },
    "mesh_driver": {
        "name": "mesh_driver",
        "description": "Read the driver state or start/stop/restart the backlog driver.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "start", "stop", "restart"],
                    "default": "status",
                }
            },
        },
    },
}


def register(ctx) -> None:
    for name, handler in (
        ("mesh_brief", mesh_brief),
        ("mesh_task", mesh_task),
        ("mesh_tasks", mesh_tasks),
        ("mesh_approvals", mesh_approvals),
        ("mesh_decide", mesh_decide),
        ("mesh_backlog_list", mesh_backlog_list),
        ("mesh_backlog_reset", mesh_backlog_reset),
        ("mesh_driver", mesh_driver),
    ):
        ctx.register_tool(
            name=name,
            toolset="mesh",
            schema=SCHEMAS[name],
            handler=handler,
            description=SCHEMAS[name]["description"],
        )
