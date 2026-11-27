"""Provider-agnostic tool-calling loop and structured output parsing."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from .backends import ChatResult, ToolCall
from .schema import ROLE_OUTPUT, Role

log = logging.getLogger(__name__)


class AgentLimitError(RuntimeError):
    """Raised when the model exceeds the tool-step budget."""


@dataclass
class AgentRun:
    content: str
    tool_steps: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)


MAX_CALLS_PER_TURN = 8

# Rough characters-per-token ratio for mixed code/JSON/English text. Deliberately
# pessimistic (real English prose is ~4, dense JSON closer to 3) because
# overrunning the server's per-slot context is a hard 500, not a warning.
CHARS_PER_TOKEN = 3.2

# A single tool result larger than this is truncated on the way into the
# transcript. `read_file`/`search_text` outputs are the usual offenders and a
# 60 KB file alone would blow a 16k context.
MAX_TOOL_OUTPUT_CHARS = 6000

TRUNCATION_MARK = "\n\n[... truncated {dropped} chars to fit the context window; narrow the call instead (search_text, offset/limit) ...]"


def approx_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def required_arguments(tools: list[dict[str, Any]] | None) -> dict[str, list[str]]:
    """Required argument names per tool, from the tool schemas we advertise."""

    required: dict[str, list[str]] = {}
    for tool in tools or []:
        function = tool.get("function") or {}
        name = function.get("name")
        if not name:
            continue
        schema = function.get("parameters") or {}
        required[name] = list(schema.get("required") or [])
    return required


def missing_arguments(
    call: ToolCall, required: dict[str, list[str]]
) -> list[str]:
    """Arguments the call must carry but does not (empty/truncated JSON)."""

    wanted = required.get(call.name) or []
    arguments = call.arguments if isinstance(call.arguments, dict) else {}
    return [key for key in wanted if key not in arguments]


def message_tokens(message: dict[str, Any]) -> int:
    total = 4  # role/framing overhead
    for key in ("content",):
        value = message.get(key)
        if isinstance(value, str):
            total += approx_tokens(value)
    calls = message.get("tool_calls")
    if calls:
        total += approx_tokens(json.dumps(calls, default=str))
    return total


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    dropped = len(text) - limit
    head = int(limit * 0.7)
    tail = limit - head
    return text[:head] + TRUNCATION_MARK.format(dropped=dropped) + (text[-tail:] if tail > 0 else "")


def fit_messages(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    budget_tokens: int = 8192,
    reserve_tokens: int = 1024,
    max_tool_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> list[dict[str, Any]]:
    """Shrink a transcript until it fits the backend's context window.

    llama.cpp does not validate ``max_tokens``/context per request: a prompt
    larger than the slot's ``n_ctx`` fails with an HTTP 500 after the whole
    prompt has been tokenised. The guard therefore caps every tool result, then
    progressively truncates the oldest tool results, then elides them, and only
    as a last resort cuts the newest user message. The system prompt and the
    most recent user turn are never dropped.
    """

    budget = max(1024, budget_tokens - max(0, reserve_tokens))
    items = [dict(message) for message in messages]
    overhead = sum(approx_tokens(json.dumps(tool, default=str)) for tool in tools or [])

    def total() -> int:
        return overhead + sum(message_tokens(message) for message in items)

    for message in items:
        if message.get("role") == "tool" and isinstance(message.get("content"), str):
            message["content"] = _truncate(message["content"], max_tool_chars)

    for floor in (max_tool_chars, 3000, 1500, 800, 400):
        if total() <= budget:
            break
        for message in items:
            if message.get("role") != "tool":
                continue
            content = message.get("content")
            if isinstance(content, str) and len(content) > floor:
                message["content"] = _truncate(content, floor)

    if total() > budget:
        for message in items:
            if total() <= budget:
                break
            if message.get("role") == "tool":
                message["content"] = "[elided: earlier tool output removed to fit the context window]"

    if total() > budget:
        for message in reversed(items):
            if total() <= budget:
                break
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str) and len(content) > 2000:
                message["content"] = _truncate(content, 2000)

    if total() > budget:
        log.warning(
            "context guard could not fit transcript: ~%d tokens > budget %d",
            total(),
            budget,
        )
    return items


def dedupe_tool_calls(calls: list[ToolCall]) -> list[ToolCall]:
    """Drop byte-identical tool calls inside one model turn.

    Small local models (ternary Q2 GGUFs in particular) sometimes emit the
    same call a dozen times in a single response. Every copy becomes a tool
    message *and* a replay entry, so the loop replays the same cached error
    until the step budget or the wall clock runs out.
    """

    seen: set[tuple[str, str]] = set()
    kept: list[ToolCall] = []
    for call in calls:
        key = (call.name, json.dumps(call.arguments, sort_keys=True, default=str))
        if key in seen:
            continue
        seen.add(key)
        kept.append(call)
        if len(kept) >= MAX_CALLS_PER_TURN:
            break
    return kept


def assistant_message(
    result: ChatResult, calls: list[ToolCall] | None = None
) -> dict[str, Any]:
    used = result.tool_calls if calls is None else calls
    return {
        "role": "assistant",
        "content": result.content or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                },
            }
            for call in used
        ],
    }


def tool_message(call: ToolCall, output: str) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call.id,
        "name": call.name,
        "content": output,
    }


async def run_agent(
    *,
    backend,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    max_steps: int,
    execute_tool: Callable[[str, dict[str, Any]], Awaitable[str]],
    on_tool_result: Callable[[ToolCall, str], Awaitable[None]] | None = None,
    **chat_options: Any,
) -> AgentRun:
    """Run chat -> tool calls -> chat until the model emits a final answer."""

    budget_tokens = int(chat_options.get("num_ctx") or 8192)
    # The server needs room for the completion inside the same slot, and a
    # reasoning model spends a large share of that on hidden tokens before it
    # writes any content. Reserve the requested completion length plus slack so
    # prompt + completion can never exceed n_ctx.
    reserve_tokens = min(
        budget_tokens // 2,
        int(chat_options.get("num_predict") or 2048) + 512,
    )
    max_tool_chars = int(chat_options.get("max_tool_chars") or MAX_TOOL_OUTPUT_CHARS)

    steps = 0
    shrink_attempts = 0
    # A truncated tool call arrives as `{}` (or with required keys missing). The
    # tool then rejects it, the model sees the rejection and re-sends the same
    # broken call, and the task burns its whole step budget on a no-op loop
    # without ever reaching a final answer. Detect the repeat and finish without
    # tools instead.
    required = required_arguments(tools)
    rejections: dict[str, int] = {}
    force_final = False
    while True:
        prompt = fit_messages(
            messages,
            tools,
            budget_tokens=budget_tokens,
            reserve_tokens=reserve_tokens,
            max_tool_chars=max_tool_chars,
        )
        log.info(
            "prompt fitted",
            extra={
                "estimated_tokens": sum(message_tokens(m) for m in prompt)
                + sum(approx_tokens(json.dumps(t, default=str)) for t in tools or []),
                "budget_tokens": budget_tokens,
                "reserve_tokens": reserve_tokens,
                "messages": len(prompt),
            },
        )
        try:
            result = await backend.chat(
                prompt,
                tools=None if force_final else (tools or None),
                model=model,
                **chat_options,
            )
        except Exception as exc:  # noqa: BLE001 - re-raised unless it is a context overflow
            text = str(exc).lower()
            overflow = "context size" in text or "context length" in text
            if overflow and shrink_attempts < 2 and budget_tokens > 4096:
                # The server rejected the prompt because prompt + completion
                # exceeded its per-slot n_ctx. The estimator is only an
                # approximation and a node may run with a larger NUM_CTX than
                # the server actually serves, so trust the server: shrink the
                # budget and refit instead of failing the whole task.
                shrink_attempts += 1
                budget_tokens = max(4096, int(budget_tokens * 0.55))
                reserve_tokens = min(budget_tokens // 2, reserve_tokens)
                log.warning(
                    "context overflow from backend; refitting at a smaller budget",
                    extra={"budget_tokens": budget_tokens, "attempt": shrink_attempts},
                )
                continue
            raise
        if not result.tool_calls:
            if force_final and not (result.content or "").strip():
                raise AgentLimitError(
                    "model produced no final answer after its tool calls were "
                    "rejected for empty/truncated arguments"
                )
            if not (result.content or "").strip():
                # Reasoning models can spend the whole completion budget on
                # hidden reasoning and then stop with no answer at all. That is
                # a budget failure, not an empty answer: name it so the worker
                # error and the task journal carry the real cause.
                raw = result.raw or {}
                choice = (raw.get("choices") or [{}])[0]
                usage = raw.get("usage") or {}
                raise AgentLimitError(
                    "backend returned an empty answer "
                    f"(finish_reason={choice.get('finish_reason')!r}, "
                    f"completion_tokens={usage.get('completion_tokens')!r}); "
                    "the model likely spent the entire num_predict budget on "
                    "reasoning tokens - raise num_predict or shrink the prompt"
                )
            return AgentRun(content=result.content, tool_steps=steps, messages=messages)

        if force_final:
            # The backend still asked for a tool although none were offered.
            # Take whatever text came with it instead of looping again.
            if (result.content or "").strip():
                return AgentRun(content=result.content, tool_steps=steps, messages=messages)
            raise AgentLimitError(
                "model kept requesting tools after they were withdrawn following "
                "repeated empty/truncated tool arguments"
            )

        if steps >= max_steps:
            # Do not burn the task on a limit error: withdraw the tools once and
            # let the model deliver whatever it has. A forced final answer is
            # almost always worth more than a hard failure (and the caller still
            # sees tool_steps == max_steps).
            if not force_final:
                force_final = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "TOOL BUDGET EXHAUSTED. Answer NOW with your final JSON "
                            "result and no tool calls."
                        ),
                    }
                )
                log.warning(
                    "tool step limit reached; forcing a final answer",
                    extra={"max_steps": max_steps},
                )
                continue
            raise AgentLimitError(f"tool step limit ({max_steps}) exceeded")

        steps += 1
        calls = dedupe_tool_calls(result.tool_calls)
        messages.append(assistant_message(result, calls))
        for call in calls:
            missing = missing_arguments(call, required)
            if missing:
                key = f"{call.name}:{','.join(missing)}"
                rejections[key] = rejections.get(key, 0) + 1
                output = (
                    f"tool call rejected: missing required argument(s) "
                    f"{', '.join(missing)} - the arguments arrived empty or "
                    f"truncated. Re-send the complete call."
                )
                repeated = rejections[key] >= 2
                if on_tool_result is not None:
                    await on_tool_result(call, output)
                log.warning(
                    "rejected tool call with missing arguments",
                    extra={"tool": call.name, "missing": missing, "repeats": rejections[key]},
                )
                messages.append(tool_message(call, output))
                if repeated:
                    force_final = True
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Your last two tool calls arrived with empty or "
                                "truncated arguments. Tools are withdrawn now. Do "
                                "not call any tool again; reply with the final JSON "
                                "object describing what you already produced."
                            ),
                        }
                    )
                continue
            try:
                output = await execute_tool(call.name, call.arguments)
            except Exception as exc:  # noqa: BLE001 - surface tool errors to the model
                output = f"tool error: {exc}"
            if on_tool_result is not None:
                await on_tool_result(call, output)
            messages.append(tool_message(call, _truncate(output, max_tool_chars)))


def extract_json_candidates(text: str) -> list[Any]:
    """Collect every JSON object/array in possibly chatty model output.

    Fenced code blocks first (models often wrap JSON in ```json fences),
    then a scan of the raw text. Order is document order.
    """

    decoder = json.JSONDecoder()
    candidates: list[Any] = []
    for block in re.findall(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL):
        try:
            value, _ = decoder.raw_decode(block.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(value, (dict, list)):
            candidates.append(value)
    scan = 0
    while scan < len(text):
        if text[scan] not in "{[":
            scan += 1
            continue
        try:
            value, end = decoder.raw_decode(text, scan)
        except json.JSONDecodeError:
            scan += 1
            continue
        if isinstance(value, (dict, list)):
            candidates.append(value)
        scan = max(end, scan + 1)
    return candidates


def extract_json(text: str) -> Any:
    """Pull the first JSON object/array out of possibly chatty model output."""

    candidates = extract_json_candidates(text)
    if not candidates:
        raise ValueError("no JSON object found in model output")
    return candidates[0]


def _tool_call_shaped(payload: Any) -> bool:
    """True for JSON tool-call echoes (name/arguments) emitted as text."""
    return isinstance(payload, dict) and {"name", "arguments"} <= set(payload)


def _role_score(model: BaseModel) -> int:
    """Content richness: prefer parsed outputs that actually carry data."""
    score = 0
    for name in ("files", "commands", "issues", "plan", "steps"):
        value = getattr(model, name, None)
        if value:
            score += len(value)
    if getattr(model, "summary", ""):
        score += 1
    if getattr(model, "question", ""):
        score += 1
    if getattr(model, "answer", ""):
        score += 1
    return score


def parse_role_output(role: Role, text: str) -> BaseModel:
    """Parse a role payload, tolerating chatter and tool-call echoes.

    Models sometimes emit a JSON tool call as plain text before their real
    result object. All JSON candidates are validated and the richest valid
    payload wins (document order breaks ties).
    """

    candidates = [c for c in extract_json_candidates(text) if not _tool_call_shaped(c)]
    best: BaseModel | None = None
    best_score = -1
    first_error: ValidationError | None = None
    for payload in candidates:
        if not isinstance(payload, dict):
            continue
        try:
            model = ROLE_OUTPUT[role].model_validate(payload)
        except ValidationError as exc:
            if first_error is None:
                first_error = exc
            continue
        score = _role_score(model)
        if score > best_score:
            best, best_score = model, score
    if best is not None:
        return best
    if first_error is not None:
        raise first_error
    raise ValueError("model output must be a JSON object")
