"""Tool-call argument parsing for the OpenAI-compatible backend."""

from memnc.backends.openai import _repair_arguments, _required_by_tool


def test_plain_json_object():
    assert _repair_arguments('{"path": "a.md"}') == ({"path": "a.md"}, None)


def test_markdown_fenced_json():
    raw = '```json\n{"path": "a.md"}\n```'
    assert _repair_arguments(raw) == ({"path": "a.md"}, None)


def test_truncated_json_is_closed():
    args, problem = _repair_arguments('{"path": "docs/roadmap.md", "content": "hallo')
    assert problem is None
    assert args["path"] == "docs/roadmap.md"


def test_truncated_nested_json_is_closed():
    args, problem = _repair_arguments('{"edits": [{"path": "a.py", "text": "x"')
    assert problem is None
    assert args["edits"][0]["path"] == "a.py"


def test_empty_arguments_are_reported():
    assert _repair_arguments("") == ({}, "empty arguments")


def test_garbage_is_reported():
    args, problem = _repair_arguments("nonsense")
    assert args == {}
    assert problem and "unparseable" in problem


def test_required_arguments_lookup():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "parameters": {"type": "object", "required": ["path"]},
            },
        },
        {"type": "function", "function": {"name": "noop", "parameters": {}}},
    ]
    assert _required_by_tool(tools) == {"read_file": ["path"], "noop": []}
