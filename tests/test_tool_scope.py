import asyncio
import json

from memnc.roles import tool_allowed
from memnc.schema import Envelope, Kind, Role
from memnc.worker import Worker


def _schema(name):
    return {"type": "function", "function": {"name": name, "parameters": {}}}


class _Tools:
    available = True

    def __init__(self):
        self.schemas = [_schema(n) for n in ("read_file", "write_file", "run_shell", "list_dir")]
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append(name)
        return "ok"


def _worker(tools):
    worker = Worker.__new__(Worker)
    worker.tools = tools
    return worker


def test_planner_and_critic_cannot_write_or_run_shell():
    for role in (Role.PLANNER, Role.CRITIC):
        assert not tool_allowed(role, "write_file")
        assert not tool_allowed(role, "run_shell")
        assert tool_allowed(role, "read_file")


def test_coder_keeps_write_and_shell():
    assert tool_allowed(Role.CODER, "write_file")
    assert tool_allowed(Role.CODER, "run_shell")


def test_unlisted_tool_is_denied_for_every_role():
    for role in (Role.PLANNER, Role.CODER, Role.CRITIC, None):
        assert not tool_allowed(role, "new_unreviewed_tool")


def test_missing_role_gets_read_only_tools():
    assert tool_allowed(None, "read_file")
    assert not tool_allowed(None, "write_file")


def test_mesh_submit_is_available_to_every_role():
    for role in (Role.PLANNER, Role.CODER, Role.CRITIC, None):
        assert tool_allowed(role, "mesh_submit")


def test_planner_is_offered_only_read_only_tools():
    names = [s["function"]["name"] for s in _worker(_Tools())._role_tools(Role.PLANNER)]
    assert names == ["read_file", "list_dir"]


def test_coder_is_offered_write_and_shell():
    names = [s["function"]["name"] for s in _worker(_Tools())._role_tools(Role.CODER)]
    assert names == ["read_file", "write_file", "run_shell", "list_dir"]


def test_dispatch_refuses_a_disallowed_call_without_running_it():
    tools = _Tools()
    envelope = Envelope(
        id="cmd1", task_id="t1", trace_id="t1", kind=Kind.COMMAND, role=Role.PLANNER, payload={}
    )
    out = json.loads(
        asyncio.run(_worker(tools)._execute_tool(envelope, "write_file", {"path": "x", "content": "y"}))
    )
    assert out["ok"] is False
    assert "not allowed" in out["error"]
    assert tools.calls == []
