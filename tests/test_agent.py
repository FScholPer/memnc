import pytest

from memnc.agent import AgentLimitError, extract_json, parse_role_output, run_agent
from memnc.backends import ChatResult, ToolCall
from memnc.schema import Role


class ScriptedBackend:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def chat(self, messages, tools=None, model="", **options):
        self.calls.append({"messages": list(messages), "tools": tools})
        if not self.results:
            raise AssertionError("backend called more often than scripted")
        return self.results.pop(0)

    async def list_models(self):
        return []

    async def close(self):
        return None


def test_extract_json_plain_and_fenced():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Sure, here it is:\n{"a": 3}\nThanks') == {"a": 3}


def test_extract_json_rejects_garbage():
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_parse_planner_output():
    output = parse_role_output(
        Role.PLANNER,
        '{"plan": [{"step": 1, "description": "x", "files": []}]}',
    )
    assert output.plan[0].description == "x"


def test_parse_critic_output_rejects_missing_verdict():
    with pytest.raises(ValueError):
        parse_role_output(Role.CRITIC, '{"issues": []}')


@pytest.mark.asyncio
async def test_agent_executes_tool_then_returns_answer():
    backend = ScriptedBackend(
        [
            ChatResult(
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a"})],
            ),
            ChatResult(content='{"approved": true}'),
        ]
    )
    executed = []

    async def execute(name, arguments):
        executed.append((name, arguments))
        return "file-content"

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[{"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
        max_steps=4,
        execute_tool=execute,
    )
    assert executed == [("read_file", {"path": "a"})]
    assert run.content == '{"approved": true}'
    assert run.tool_steps == 1

    second_call_messages = backend.calls[1]["messages"]
    assert second_call_messages[-1]["role"] == "tool"
    assert second_call_messages[-1]["content"] == "file-content"
    assert second_call_messages[-2]["tool_calls"][0]["function"]["name"] == "read_file"


@pytest.mark.asyncio
async def test_agent_converts_tool_errors_into_messages():
    backend = ScriptedBackend(
        [
            ChatResult(
                content="",
                tool_calls=[ToolCall(id="c1", name="boom", arguments={})],
            ),
            ChatResult(content="done"),
        ]
    )

    async def execute(name, arguments):
        raise RuntimeError("kaput")

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        max_steps=2,
        execute_tool=execute,
    )
    assert run.tool_steps == 1
    assert "kaput" in backend.calls[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_agent_honours_step_limit():
    """At the limit the tools are withdrawn once and a text answer is accepted."""
    tool_call = ChatResult(content="", tool_calls=[ToolCall(id="c", name="t", arguments={})])
    backend = ScriptedBackend(
        [tool_call, tool_call, tool_call, ChatResult(content='{"done": true}', tool_calls=[])]
    )

    async def execute(name, arguments):
        return "ok"

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[],
        tools=[{"type": "function", "function": {"name": "t"}}],
        max_steps=2,
        execute_tool=execute,
    )
    assert run.content == '{"done": true}'
    assert run.tool_steps == 2
    # the forced-final call must be made without tools, not with them
    assert backend.calls[-1]["tools"] is None


@pytest.mark.asyncio
async def test_agent_raises_when_backend_ignores_withdrawn_tools():
    """A backend that keeps calling tools after the forced final still fails."""
    tool_call = ChatResult(content="", tool_calls=[ToolCall(id="c", name="t", arguments={})])
    backend = ScriptedBackend([tool_call, tool_call, tool_call, tool_call])

    async def execute(name, arguments):
        return "ok"

    with pytest.raises(AgentLimitError):
        await run_agent(
            backend=backend,
            model="m",
            messages=[],
            tools=[],
            max_steps=2,
            execute_tool=execute,
        )


@pytest.mark.asyncio
async def test_agent_dedupes_identical_tool_calls_in_one_turn():
    duplicated = [
        ToolCall(id=f"c{i}", name="read_file", arguments={"path": "docs/roadmap.md"})
        for i in range(6)
    ]
    backend = ScriptedBackend(
        [
            ChatResult(content="", tool_calls=duplicated),
            ChatResult(content='{"approved": true}'),
        ]
    )
    executed: list[str] = []

    async def execute(name, arguments):
        executed.append(name)
        return "ok"

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        max_steps=5,
        execute_tool=execute,
    )

    assert executed == ["read_file"]
    assert run.tool_steps == 1
    assistant = next(m for m in run.messages if m["role"] == "assistant")
    assert len(assistant["tool_calls"]) == 1


@pytest.mark.asyncio
async def test_agent_caps_tool_calls_per_turn():
    many = [
        ToolCall(id=f"c{i}", name="read_file", arguments={"path": f"f{i}.md"})
        for i in range(20)
    ]
    backend = ScriptedBackend(
        [ChatResult(content="", tool_calls=many), ChatResult(content='{"approved": true}')]
    )

    async def execute(name, arguments):
        return "ok"

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        max_steps=5,
        execute_tool=execute,
    )

    assistant = next(m for m in run.messages if m["role"] == "assistant")
    assert len(assistant["tool_calls"]) == 8


class OverflowingBackend(ScriptedBackend):
    """Rejects the first prompt the way llama-server does when prompt+completion
    exceed the per-slot n_ctx, then accepts the refitted (smaller) prompt."""

    def __init__(self, results):
        super().__init__(results)
        self.budgets = []

    async def chat(self, messages, tools=None, model="", **options):
        self.budgets.append(sum(len(str(m.get("content"))) for m in messages))
        if len(self.budgets) == 1:
            raise RuntimeError(
                "Client error '400 Bad Request' ... "
                "request (84470 tokens) exceeds the available context size (65536 tokens)"
            )
        return await super().chat(messages, tools=tools, model=model, **options)


@pytest.mark.asyncio
async def test_agent_refits_on_context_overflow_instead_of_failing():
    backend = OverflowingBackend([ChatResult(content="done")])
    messages: list[dict] = [{"role": "system", "content": "be brief"}]
    # ~18k chars of tool output: fits a 16k budget, does not fit the refitted one.
    for i in range(6):
        messages.append(
            {"role": "assistant", "content": f"step {i}", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]}
        )
        messages.append(
            {"role": "tool", "tool_call_id": f"c{i}", "name": "read_file", "content": "y" * 3000}
        )
    messages.append({"role": "user", "content": "now finish"})
    async def _no_tool(name, args):  # pragma: no cover - no tool call expected
        return ""

    run = await run_agent(
        backend=backend,
        model="m",
        messages=messages,
        tools=[],
        max_steps=2,
        execute_tool=_no_tool,
        num_ctx=16384,
        num_predict=4096,
        max_tool_chars=40000,
    )
    assert run.content == "done"
    assert len(backend.budgets) == 2
    assert backend.budgets[1] < backend.budgets[0]


WRITE_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "write_file",
        "description": "write a file",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
}


@pytest.mark.asyncio
async def test_agent_withdraws_tools_on_repeated_empty_arguments():
    """A truncated tool call arrives as `{}`; replaying it must not eat the budget."""

    broken = ChatResult(
        content="",
        tool_calls=[ToolCall(id="c", name="write_file", arguments={})],
    )
    backend = ScriptedBackend(
        [
            broken,
            broken,
            ChatResult(content='{"artifacts": ["is_prime.py"], "summary": "done"}'),
        ]
    )
    executed: list[str] = []

    async def execute(name, arguments):
        executed.append(name)
        return "ok"

    run = await run_agent(
        backend=backend,
        model="m",
        messages=[{"role": "user", "content": "go"}],
        tools=[WRITE_FILE_TOOL],
        max_steps=12,
        execute_tool=execute,
    )

    assert executed == []
    assert run.tool_steps == 2
    assert "is_prime.py" in run.content
    # The third request must not advertise tools any more.
    assert backend.calls[-1]["tools"] is None
