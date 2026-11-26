"""OpenAI-compatible ``/v1/chat/completions`` backend."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from . import ChatResult, ToolCall, endpoint, parse_arguments, request_json

log = logging.getLogger(__name__)


def _repair_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Best-effort parse of a tool-call ``arguments`` string.

    Reasoning models served by llama.cpp can cut the argument JSON mid-object
    when ``num_predict`` runs out, and some templates wrap it in markdown.
    Returns ``(arguments, problem)``; ``problem`` is a short reason when the
    payload could not be understood at all.
    """

    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if not text:
        return {}, "empty arguments"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed, None
    if parsed is not None:
        return {}, f"arguments are {type(parsed).__name__}, expected object"

    start = text.find("{")
    if start >= 0:
        candidate = text[start:]
        try:
            parsed, _ = json.JSONDecoder().raw_decode(candidate)
            if isinstance(parsed, dict):
                return parsed, None
        except json.JSONDecodeError:
            pass
        # Truncated object: close the open string/brackets and retry.
        open_string = False
        escaped = False
        stack: list[str] = []
        for ch in candidate:
            if open_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    open_string = False
                continue
            if ch == '"':
                open_string = True
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                stack.pop()
        repaired = candidate + ('"' if open_string else "") + "".join(reversed(stack))
        try:
            parsed = json.loads(repaired)
            if isinstance(parsed, dict):
                return parsed, None
        except json.JSONDecodeError:
            pass
    return {}, f"unparseable arguments: {text[:200]!r}"


def _required_by_tool(tools: list[dict[str, Any]] | None) -> dict[str, list[str]]:
    required: dict[str, list[str]] = {}
    for tool in tools or []:
        function = tool.get("function") or {}
        name = function.get("name")
        if not name:
            continue
        schema = function.get("parameters") or {}
        required[name] = list(schema.get("required") or [])
    return required


class OpenAIBackend:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout: float = 180.0,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str = "",
        **options: Any,
    ) -> ChatResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": options.get("temperature", 0.2),
            "max_tokens": options.get("num_predict", 4096),
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = options.get("tool_choice", "auto")

        data = await request_json(
            self._client,
            "POST",
            endpoint(self.base_url, "/v1/chat/completions"),
            body=body,
            headers=self._headers(),
            timeout=self.timeout,
            retries=self.max_retries,
        )
        choices = data.get("choices") or [{}]
        message = choices[0].get("message") or {}
        calls: list[ToolCall] = []
        required = _required_by_tool(tools if tools else None)
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") or {}
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                arguments, problem = _repair_arguments(arguments)
                if problem:
                    log.warning(
                        "tool call %r from %s: %s",
                        function.get("name", ""),
                        model or "model",
                        problem,
                    )
            missing = [key for key in required.get(function.get("name", ""), []) if key not in (arguments or {})]
            if missing:
                log.warning(
                    "tool call %r from %s is missing required argument(s) %s",
                    function.get("name", ""),
                    model or "model",
                    ", ".join(missing),
                )
            calls.append(
                ToolCall(
                    id=raw.get("id") or f"call_{len(calls)}",
                    name=function.get("name", ""),
                    arguments=parse_arguments(arguments),
                )
            )
        return ChatResult(
            content=message.get("content") or "",
            tool_calls=calls,
            raw=data,
        )

    async def list_models(self) -> list[str]:
        data = await request_json(
            self._client,
            "GET",
            endpoint(self.base_url, "/v1/models"),
            headers=self._headers(),
            timeout=min(self.timeout, 15),
            retries=1,
        )
        # OpenAI shape: {"data": [{"id": ...}]}. Some compatible servers
        # (llama.cpp builds, gateways) return an Ollama-like {"models": [...]}.
        entries = data.get("data") or data.get("models") or []
        models: list[str] = []
        for entry in entries:
            if isinstance(entry, str):
                models.append(entry)
                continue
            name = entry.get("id") or entry.get("name") or entry.get("model")
            if name:
                models.append(name)
        return models
