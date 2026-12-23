"""reactifact.tools.native — OpenAI-style native tool-calling wire helpers.

`reactifact.providers.LLMProvider`/`LLMRequest` are text-only by design: no
`tools`/`tool_calls` fields. `LLMRequest.extra` forwards arbitrary
provider-specific fields verbatim, and `LLMResponse.raw` preserves the full,
unparsed response body (`providers/chat.py`'s `OpenAICompatProvider` confirms
both). This module owns the small, focused helpers for native tool calling:
building the `tools=[...]` array from `Tool`s, parsing provider-native tool
calls (OpenAI-compatible `tool_calls`, Anthropic `tool_use`, Gemini
`functionCall`, plus DSML/textual fallbacks), and streamed delta accumulation.

The canonical multi-round loop built on these helpers is
`reactifact.tools.loop.ToolLoop`; `ToolUse(mode="native")` wires it into a
Flow node. Keeping that policy/loop layer separate keeps these functions
composable for callers with their own retry/fallback/history shape.

    tools = tools_payload([search_knowledge, read_source])
    response = await native_complete(context, messages=my_messages, tools=tools)
    calls = parse_tool_calls(response) if response is not None else []
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from pydantic import BaseModel, Field

from ..context import Context
from ..logging import get_logger
from ..providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
    Role,
    ToolCallDelta,
)
from ..resources import RuntimeResources
from .base import Tool

logger = get_logger(__name__)


class ToolCall(BaseModel):
    """One parsed entry from `message.tool_calls` (OpenAI wire format)."""

    id: str = ""
    name: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    #: Set when `function.arguments` was malformed JSON (args then falls back
    #: to `{}` for backward compatibility; excluded from equality).
    parse_error: str = Field(default="")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ToolCall):
            return False
        return (
            self.id == other.id and self.name == other.name and self.args == other.args
        )


def tools_payload(tools: Sequence[Tool] | dict[str, Tool]) -> list[dict[str, Any]]:
    """Builds the OpenAI `tools=[...]` array from `Tool`s — `Tool.schema` is
    already the right JSON-schema shape (`tools.py`), this just wraps it."""
    values = tools.values() if isinstance(tools, dict) else tools
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.schema,
            },
        }
        for t in values
        if getattr(t, "visible_to_llm", True)
    ]


def _parse_tool_call_entries(calls: list[Any]) -> list[ToolCall]:
    """Parse iterable OpenAI-style `tool_calls` dicts into `ToolCall`s."""
    parsed: list[ToolCall] = []
    seen_ids: set[str] = set()
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        if not isinstance(function, dict):
            continue
        raw_args = function.get("arguments") or "{}"
        parse_error = ""
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            try:
                decoded = json.loads(raw_args)
            except (TypeError, ValueError) as exc:
                logger.debug(
                    "tools.native: malformed tool_call arguments: %.160r",
                    raw_args,
                )
                decoded = {}
                parse_error = f"invalid JSON arguments: {exc}"
            if isinstance(decoded, dict):
                args = decoded
            else:
                args = {}
                parse_error = parse_error or (
                    f"tool arguments must decode to an object, got "
                    f"{type(decoded).__name__}"
                )
        raw_id = str(call.get("id") or "").strip()
        call_id = raw_id or f"call_{index}"
        if call_id in seen_ids:
            suffix = index
            while f"call_{suffix}" in seen_ids:
                suffix += 1
            call_id = f"call_{suffix}"
        seen_ids.add(call_id)
        parsed.append(
            ToolCall(
                id=call_id,
                name=str(function.get("name", "")),
                args=args,
                parse_error=parse_error,
            )
        )
    return parsed


def _arguments_json(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return "{}"
    return json.dumps(value, ensure_ascii=False, default=str)


def parse_tool_calls(response: LLMResponse) -> list[ToolCall]:
    """Extracts native tool calls from the provider's raw response.

    Supports the OpenAI-compatible `choices[0].message.tool_calls` wire shape
    (`providers/chat.py`), Anthropic Messages `content[]` `tool_use` blocks,
    and Gemini `candidates[0].content.parts[]` `functionCall` parts.
    `LLMResponse.raw` preserves each provider's full JSON body — this is
    deliberately the only place that reaches into it. Malformed `arguments`
    JSON parses to `{}` rather than raising (§67 — the model's mistake is not
    a crash), same tolerance `structured_llm.parse_structured` uses;
    `ToolCall.parse_error` records the reason for callers that want to surface
    it back to the model.
    """
    if not isinstance(response.raw, dict):
        return []
    raw = response.raw
    choices = raw.get("choices")
    if isinstance(choices, list) and choices:
        choice = choices[0]
        if isinstance(choice, dict):
            message = choice.get("message") or {}
            if isinstance(message, dict):
                calls = message.get("tool_calls") or []
                if isinstance(calls, list):
                    return _parse_tool_call_entries(calls)
        return []

    content = raw.get("content")
    if isinstance(content, list):
        entries: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name") or "")
            if not name:
                continue
            entries.append(
                {
                    "id": str(block.get("id") or ""),
                    "function": {
                        "name": name,
                        "arguments": _arguments_json(block.get("input")),
                    },
                }
            )
        return _parse_tool_call_entries(entries)

    candidates = raw.get("candidates")
    if isinstance(candidates, list) and candidates:
        candidate = candidates[0] if isinstance(candidates[0], dict) else {}
        candidate_content = (
            candidate.get("content") if isinstance(candidate, dict) else {}
        )
        parts = (
            candidate_content.get("parts")
            if isinstance(candidate_content, dict)
            else None
        )
        if isinstance(parts, list):
            entries = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                function_call = part.get("functionCall")
                if not isinstance(function_call, dict):
                    continue
                name = str(function_call.get("name") or "")
                if not name:
                    continue
                entries.append(
                    {
                        "id": str(function_call.get("id") or part.get("id") or ""),
                        "function": {
                            "name": name,
                            "arguments": _arguments_json(function_call.get("args")),
                        },
                    }
                )
            return _parse_tool_call_entries(entries)
    return []


#: Textual markers some providers emit instead of native `tool_calls` (DeepSeek
#: DSML, Hermes-style XML). Kept conservative: a false positive only costs one
#: fallback attempt, but a normal answer should not be mistaken for a call.
_TEXTUAL_MARKERS = (
    "DSML",
    "<|tool_calls",
    "<tool_calls",
    "<tool_call>",
    "<|tool_call>",
    "<|function_call",
    "<function_call",
    "｜tool_calls",
)

#: Opening/closing of a textual tool-call tag: optional pipes, an optional
#: ``DSML`` token and any whitespace around them. Covers the simplified
#: ``<invoke>``/``<｜invoke>`` shape and the real DeepSeek DSML one —
#: ``<｜｜DSML｜｜invoke>``, ``<｜｜DSML｜｜ parameter>`` — in both ASCII ``|`` and
#: fullwidth ``｜`` pipes.
_TAG_OPEN = r"<[|｜\s]*(?:DSML[|｜\s]*)?"
_TAG_CLOSE = r"</[|｜\s]*(?:DSML[|｜\s]*)?"
#: An opening *or* closing tag, used only to detect markup (not to parse it).
_TAG_ANY = r"</?[|｜\s]*(?:DSML[|｜\s]*)?"
#: A quoted attribute value (``name="…"`` / ``name='…'``), captured as ``name``.
_ATTR_NAME = r"""(?P<quote>["'])(?P<name>.+?)(?P=quote)"""

#: Tag-shaped fallback for markup that is truncated or lacks the literal
#: ``DSML`` word (e.g. a lone ``</｜｜ parameter>``). A regex, not a substring,
#: so normal prose mentioning ``<tool>`` is not caught by accident.
_TEXTUAL_TAG_RE = re.compile(
    rf"{_TAG_ANY}(?:invoke|parameter|calls|tool_calls?|function_calls?)\b",
    re.IGNORECASE,
)


def looks_like_tool_markup(text: str) -> bool:
    """Whether `text` looks like tool-call markup rather than a real answer."""
    if not text:
        return False
    return any(marker in text for marker in _TEXTUAL_MARKERS) or bool(
        _TEXTUAL_TAG_RE.search(text)
    )


def _parse_argument(value: str) -> Any:
    try:
        return json.loads(value)
    except ValueError:
        return value


def parse_textual_tool_calls(
    text: str,
    *,
    id_prefix: str = "textual",
    start: int = 0,
) -> list[ToolCall]:
    """Best-effort extraction of tool calls from textual markup.

    Handles the two shapes seen in the wild:

    - Hermes / JSON-in-tag: `<tool_call>{"name": …, "arguments": {…}}</tool_call>`
    - DSML / XML-ish: `<｜invoke name="x"><｜parameter name="y">z</…></…>`
      and the real DeepSeek shape `<｜｜DSML｜｜invoke name="x">…</｜｜DSML｜｜
      invoke>` (ASCII `|` or fullwidth `｜` pipes, optional ``DSML`` token and
      whitespace, single or double quotes).

    Truncated markup (closing tags with no opening ``invoke``) yields `[]` —
    there is no name/arguments to recover — but `looks_like_tool_markup`
    still returns `True` so a caller can fall back instead of showing it.

    Used by `parse_tool_calls_with_textual` (the default parser for
    `ToolLoop`) and available standalone for custom loops. Malformed markup
    yields `[]`, never raises — the same tolerant contract as
    `parse_tool_calls`. `id_prefix`/`start` keep standalone calls unique
    across successive parses; `ToolLoop` also normalizes ids across rounds.
    """
    if not looks_like_tool_markup(text):
        return []
    calls: list[ToolCall] = []
    for match in re.finditer(
        r"<tool_call>\s*(\{.*?\})\s*</tool_call>", text, re.DOTALL
    ):
        try:
            payload = json.loads(match.group(1))
        except ValueError:
            continue
        name = payload.get("name") or payload.get("tool")
        if not name:
            continue
        args = payload.get("arguments", payload.get("args", {}))
        if isinstance(args, str):
            parsed = _parse_argument(args)
            args = parsed if isinstance(parsed, dict) else {"input": parsed}
        calls.append(
            ToolCall(
                id=f"{id_prefix}:{start + len(calls)}",
                name=name,
                args=args or {},
            )
        )
    if calls:
        return calls
    for invoke in re.finditer(
        rf"{_TAG_OPEN}invoke\s+name={_ATTR_NAME}[^>]*>(?P<body>.*?)"
        rf"{_TAG_CLOSE}invoke\s*>",
        text,
        re.DOTALL | re.IGNORECASE,
    ):
        name, body = invoke.group("name"), invoke.group("body")
        call_args: dict[str, Any] = {}
        for param in re.finditer(
            rf"{_TAG_OPEN}parameter\s+name={_ATTR_NAME}[^>]*>(?P<value>.*?)"
            rf"{_TAG_CLOSE}parameter\s*>",
            body,
            re.DOTALL | re.IGNORECASE,
        ):
            call_args[param.group("name")] = _parse_argument(
                param.group("value").strip()
            )
        calls.append(
            ToolCall(
                id=f"{id_prefix}:{start + len(calls)}",
                name=name,
                args=call_args,
            )
        )
    return calls


def parse_tool_calls_with_textual(response: LLMResponse) -> list[ToolCall]:
    """Native `tool_calls` first, then textual markup as a fallback.

    Default parser for `ToolLoop`: handles providers that sometimes return
    DSML/XML instead of the OpenAI wire shape, and records malformed argument
    JSON in `ToolCall.parse_error`.
    """
    return parse_tool_calls(response) or parse_textual_tool_calls(response.text)


@dataclass
class _StreamingToolCall:
    id: str = ""
    name_parts: list[str] = field(default_factory=list)
    argument_parts: list[str] = field(default_factory=list)


class ToolCallAccumulator:
    """Assembles fragmented streamed tool-call deltas into complete `ToolCall`s.

    Fragments are grouped by `ToolCallDelta.index`; `name`/`arguments` are
    concatenated across chunks (OpenAI/DeepSeek stream JSON arguments as text
    fragments), while the first non-empty `id` wins. `raw_tool_calls()` returns
    OpenAI-wire-compatible dicts for trace/transcript use.
    """

    def __init__(self) -> None:
        self._calls: dict[int, _StreamingToolCall] = {}

    def feed(self, deltas: Sequence[ToolCallDelta]) -> None:
        for delta in deltas:
            part = self._calls.setdefault(delta.index, _StreamingToolCall())
            if delta.id and not part.id:
                part.id = str(delta.id)
            if delta.name:
                part.name_parts.append(str(delta.name))
            if delta.arguments:
                part.argument_parts.append(str(delta.arguments))

    def raw_tool_calls(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for index in sorted(self._calls):
            part = self._calls[index]
            name = "".join(part.name_parts)
            arguments = "".join(part.argument_parts)
            if not part.id and not name and not arguments:
                continue
            result.append(
                {
                    "id": part.id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments or "{}"},
                }
            )
        return result

    def tool_calls(self) -> list[ToolCall]:
        return _parse_tool_call_entries(self.raw_tool_calls())


class NativeStreamAccumulator:
    """Collects `LLMResponseChunk`s into final text, tool calls and `LLMResponse`."""

    def __init__(self) -> None:
        self._text_parts: list[str] = []
        self._reasoning_parts: list[str] = []
        self._tool_calls = ToolCallAccumulator()
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] = {}
        self.last_raw: Any = None

    def feed(self, chunk: LLMResponseChunk) -> None:
        if chunk.text:
            self._text_parts.append(chunk.text)
        if chunk.reasoning:
            self._reasoning_parts.append(chunk.reasoning)
        if chunk.tool_calls:
            self._tool_calls.feed(chunk.tool_calls)
        if chunk.finish_reason is not None:
            self.finish_reason = chunk.finish_reason
        if chunk.usage:
            self.usage.update(chunk.usage)
        if chunk.raw is not None:
            self.last_raw = chunk.raw

    @property
    def text(self) -> str:
        return "".join(self._text_parts)

    @property
    def reasoning(self) -> str:
        return "".join(self._reasoning_parts)

    def tool_calls(self) -> list[ToolCall]:
        return self._tool_calls.tool_calls()

    def response(self) -> LLMResponse:
        """Final `LLMResponse` with an OpenAI-compatible `raw` tool_calls body."""
        raw_calls = self._tool_calls.raw_tool_calls()
        message: dict[str, Any] = {"content": self.text}
        if raw_calls:
            message["tool_calls"] = raw_calls
        raw: dict[str, Any] = {
            "choices": [
                {
                    "message": message,
                    "finish_reason": self.finish_reason,
                }
            ]
        }
        if self.usage:
            raw["usage"] = dict(self.usage)
        return LLMResponse(
            text=self.text,
            raw=raw,
            finish_reason=self.finish_reason,
            usage=dict(self.usage),
            reasoning=self.reasoning,
        )


def _llm_from(
    source: Context | RuntimeResources | LLMProvider | None,
) -> LLMProvider | None:
    if source is None:
        return None
    if isinstance(source, Context):
        return source.resources.llm
    if isinstance(source, RuntimeResources):
        return source.llm
    return source


async def native_complete(
    source: Context | RuntimeResources | LLMProvider | None,
    *,
    messages: list[dict[str, Any]],
    tools: Sequence[Tool] | dict[str, Tool] = (),
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> LLMResponse | None:
    """One native tool-calling turn.

    `messages` are raw OpenAI-format dicts (system/user/assistant-with-
    `tool_calls`/tool-with-`tool_call_id`) — not `providers.Message`, which
    has no field for either. The full, verbatim dicts go via
    `LLMRequest.extra["messages"]`, which every `OpenAICompatProvider`-family
    provider applies *after* building its own messages list from
    `LLMRequest.messages` (`providers/chat.py`'s `_payload` — `request.extra`
    is merged into the payload last, overriding anything built from typed
    fields). Anthropic and Gemini translate the same raw history/tools into
    their native wire shapes; that's the documented escape hatch for
    provider-specific wire shapes, not a hack.

    `LLMRequest.messages` is *also* populated, with a best-effort typed
    rendering (role + content, `tool_calls`/`tool_call_id` dropped — `Message`
    has no field for either). `OpenAICompatProvider` ignores it in favor of
    the full-fidelity `extra["messages"]`, but a `LLMProvider` that doesn't
    know this module's `extra` convention still sees a real conversation
    instead of an empty list.

    `source` may be a `Context`, a `RuntimeResources`, an `LLMProvider`, or
    `None`; only the provider is used. Pass a `Context` when it is already in
    scope, or a provider/resources object from a typed dependency.

    Returns `None` if no provider is configured (§67 — the same honest
    no-provider fallback `structured_llm` uses) or the provider call itself
    raised (network/outage) — logged, not raised further. Bring your own
    history/retry/approval logic around this — see the module docstring
    for why that isn't this function's job.
    """
    llm = _llm_from(source)
    if llm is None:
        return None
    request = _native_request(
        messages,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    try:
        return await llm.complete(request)
    except Exception as exc:
        logger.warning("tools.native: provider call failed: %r", exc)
        return None


def _native_request(
    messages: list[dict[str, Any]],
    *,
    tools: Sequence[Tool] | dict[str, Tool] = (),
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> LLMRequest:
    extra: dict[str, Any] = {"messages": messages}
    payload_tools = tools_payload(tools)
    if payload_tools:
        extra["tools"] = payload_tools
        extra["tool_choice"] = "auto"
    typed_messages = []
    for message in messages:
        role = str(message.get("role", "user"))
        if role not in {"system", "user", "assistant", "tool"}:
            role = "user"  # e.g. OpenAI's newer "developer" role
        typed_messages.append(
            Message(role=cast(Role, role), content=str(message.get("content") or ""))
        )
    return LLMRequest(
        messages=typed_messages,
        temperature=temperature,
        max_tokens=max_tokens,
        extra=extra,
    )


async def native_stream(
    source: Context | RuntimeResources | LLMProvider | None,
    *,
    messages: list[dict[str, Any]],
    tools: Sequence[Tool] | dict[str, Tool] = (),
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> AsyncIterator[LLMResponseChunk]:
    """Streams one native tool-calling turn as `LLMResponseChunk`s.

    Same provider-translated wire contract as `native_complete` (raw
    OpenAI-format `messages` via `extra["messages"]`, `tools_payload` in
    `extra["tools"]`), but calls `provider.stream()` so text deltas and
    `ToolCallDelta` fragments arrive as they are generated. Feed chunks into
    `NativeStreamAccumulator` to collect
    final text/tool calls/response. No configured provider yields nothing;
    provider exceptions propagate (including cancellation) so the caller owns
    retry/error policy.
    """
    llm = _llm_from(source)
    if llm is None:
        return
    request = _native_request(
        messages,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    async for chunk in llm.stream(request):
        yield chunk


__all__ = [
    "NativeStreamAccumulator",
    "ToolCall",
    "ToolCallAccumulator",
    "looks_like_tool_markup",
    "native_complete",
    "native_stream",
    "parse_textual_tool_calls",
    "parse_tool_calls",
    "parse_tool_calls_with_textual",
    "tools_payload",
]
