"""reactifact.tools.native — OpenAI-style native tool-calling
(`message.tool_calls`), as composable functions, not a parallel loop class.

`reactifact.providers.LLMProvider`/`LLMRequest` are text-only by design: no
`tools`/`tool_calls` fields. That's not a missing feature to patch with a
new execution loop — `LLMRequest.extra` already forwards arbitrary
provider-specific fields verbatim, and `LLMResponse.raw` already preserves
the full, unparsed response body (`providers/chat.py`'s `OpenAICompatProvider`
confirms both). What's genuinely missing is small, focused helpers for this
one well-known wire shape: building the `tools=[...]` array from `Tool`s,
and parsing `message.tool_calls` back out — not a `ToolUseHITL`-shaped
reactive loop with its own persisted-history artifact and approval gate.

That loop *was* built here initially, and got cut back to this: nothing
concrete has asked for a reactive, multi-round, HITL-gated native
tool-calling loop yet — real usage turned out to be a single decision step
inside a caller's own produce, with its own retry/fallback logic and its
own message-history shape already built from domain artifacts. Building
the bigger thing on spec, before a second real use case asks for it,
would have been exactly the kind of complexity these functions exist to
avoid. If a genuine multi-round native tool-calling conversation with an
approval gate on destructive tools shows up, build that loop against a
concrete case then — these functions are what it would be built on top of.

    tools = tools_payload([search_knowledge, read_source])
    response = await native_complete(context, messages=my_messages, tools=tools)
    calls = parse_tool_calls(response) if response is not None else []
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, cast

from pydantic import BaseModel, Field

from ..context import Context
from ..logging import get_logger
from ..providers import LLMProvider, LLMRequest, LLMResponse, Message, Role
from ..resources import RuntimeResources
from .base import Tool

logger = get_logger(__name__)


class ToolCall(BaseModel):
    """One parsed entry from `message.tool_calls` (OpenAI wire format)."""

    id: str = ""
    name: str = ""
    args: dict[str, Any] = Field(default_factory=dict)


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


def parse_tool_calls(response: LLMResponse) -> list[ToolCall]:
    """Extracts `message.tool_calls` from the provider's raw response.

    `LLMResponse.raw` is the full, unparsed JSON body every
    `OpenAICompatProvider`-family provider already returns
    (`providers/chat.py`) — this is deliberately the only place that reaches
    into it, so a provider shaping `raw` differently only needs to override
    this one function, not anything that calls it. Malformed `arguments`
    JSON parses to `{}` rather than raising (§67 — the model's mistake is
    not a crash), same tolerance `structured_llm.parse_structured` uses.
    """
    if not isinstance(response.raw, dict):
        return []
    choices = response.raw.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return []
    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        return []
    calls = message.get("tool_calls") or []
    if not isinstance(calls, list):
        return []
    parsed: list[ToolCall] = []
    seen_ids: set[str] = set()
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        if not isinstance(function, dict):
            continue
        raw_args = function.get("arguments") or "{}"
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            try:
                decoded = json.loads(raw_args)
            except (TypeError, ValueError):
                logger.debug(
                    "tools.native: malformed tool_call arguments: %.160r",
                    raw_args,
                )
                decoded = {}
            args = decoded if isinstance(decoded, dict) else {}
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
            )
        )
    return parsed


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

    Opt-in: pass it as `parse_calls=` to `run_tool_loop` (or compose it with
    `parse_tool_calls` via `parse_tool_calls_with_textual`). Malformed markup
    yields `[]`, never raises — the same tolerant contract as
    `parse_tool_calls`. `id_prefix`/`start` keep standalone calls unique
    across successive parses; `run_tool_loop` also normalizes ids across
    rounds.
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

    Drop-in `parse_calls=` for `run_tool_loop` on providers that sometimes
    return DSML/XML instead of the OpenAI wire shape.
    """
    return parse_tool_calls(response) or parse_textual_tool_calls(response.text)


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
    fields). That's the documented escape hatch for provider-specific wire
    shapes, not a hack — see `_payload`'s own comment on arbitrary `extra`
    fields.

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
    request = LLMRequest(
        messages=typed_messages,
        temperature=temperature,
        max_tokens=max_tokens,
        extra=extra,
    )
    try:
        return await llm.complete(request)
    except Exception as exc:
        logger.warning("tools.native: provider call failed: %r", exc)
        return None


__all__ = [
    "ToolCall",
    "looks_like_tool_markup",
    "native_complete",
    "parse_textual_tool_calls",
    "parse_tool_calls",
    "parse_tool_calls_with_textual",
    "tools_payload",
]
