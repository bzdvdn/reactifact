"""Anthropic — Messages API (not OpenAI-compatible: a separate contract)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .._httpx import LoopBoundClient
from ._retry import with_retry, with_stream_retry
from .contracts import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
    auth_value,
)


def _tool_input(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _append_anthropic_message(
    messages: list[dict[str, Any]], role: str, content: Any
) -> None:
    if messages and messages[-1]["role"] == role:
        previous = messages[-1]["content"]
        if isinstance(previous, str):
            previous_blocks: list[dict[str, Any]] = (
                [{"type": "text", "text": previous}] if previous else []
            )
        else:
            previous_blocks = list(previous)
        if isinstance(content, str):
            new_blocks: list[dict[str, Any]] = (
                [{"type": "text", "text": content}] if content else []
            )
        else:
            new_blocks = list(content)
        blocks = previous_blocks + new_blocks
        messages[-1] = {"role": role, "content": blocks}
        return
    messages.append({"role": role, "content": content})


def _anthropic_messages(
    raw_messages: list[Any],
) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user")
        content = item.get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
            continue
        if role == "tool":
            tool_result = {
                "type": "tool_result",
                "tool_use_id": str(item.get("tool_call_id") or ""),
                "content": str(content or ""),
            }
            _append_anthropic_message(messages, "user", [tool_result])
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            tool_calls = item.get("tool_calls")
            if isinstance(tool_calls, list):
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    function = call.get("function")
                    if not isinstance(function, dict):
                        continue
                    name = str(function.get("name") or "")
                    if not name:
                        continue
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(call.get("id") or ""),
                            "name": name,
                            "input": _tool_input(function.get("arguments")),
                        }
                    )
            if blocks:
                if len(blocks) == 1 and blocks[0]["type"] == "text":
                    _append_anthropic_message(messages, "assistant", blocks[0]["text"])
                else:
                    _append_anthropic_message(messages, "assistant", blocks)
            continue
        if role == "user":
            _append_anthropic_message(messages, "user", str(content or ""))
    if not messages:
        messages.append({"role": "user", "content": ""})
    return "\n\n".join(system_parts), messages


def _anthropic_tools(raw_tools: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_tools, list):
        return []
    tools: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, dict):
            continue
        function = (
            item.get("function") if isinstance(item.get("function"), dict) else item
        )
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "")
        if not name:
            continue
        tool: dict[str, Any] = {
            "name": name,
            "input_schema": function.get("parameters")
            or {"type": "object", "properties": {}},
        }
        description = function.get("description")
        if description:
            tool["description"] = str(description)
        tools.append(tool)
    return tools


def _anthropic_tool_choice(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if value == "auto":
        return {"type": "auto"}
    if value in ("any", "required"):
        return {"type": "any"}
    return None


class AnthropicProvider(LLMProvider):
    """Provider for the Anthropic Messages API (/v1/messages, x-api-key).

    Auth defaults to the Anthropic convention (`x-api-key` header, raw key) but
    is configurable like the other providers (auth_header/auth_scheme/proxy).
    `response_format` does not exist in Anthropic — structured output is obtained
    via plain JSON in the text (the tolerant parse_structured covers this).
    Native tool calling maps OpenAI-format tool history and tools to Anthropic
    `tool_use`/`tool_result` blocks and streams `input_json_delta` fragments as
    `ToolCallDelta`s.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "claude-3-5-sonnet-latest",
        base_url: str = "https://api.anthropic.com/v1",
        timeout: float = 90.0,
        transport: Any | None = None,
        extra_headers: dict[str, str] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        proxy: str | None = None,
        auth_header: str = "x-api-key",
        auth_scheme: str | None = None,
        retry_attempts: int = 3,
        retry_backoff: float = 0.5,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        # Anthropic's Messages API requires `max_tokens`; 4096 is the library
        # default. Pass an explicit value to change it, or override per call.
        self.max_tokens = max_tokens if max_tokens is not None else 4096
        self.temperature = temperature
        self.retry_attempts = retry_attempts
        self.retry_backoff = retry_backoff
        self._headers = {
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
            **(extra_headers or {}),
        }
        self._headers.setdefault(auth_header.lower(), auth_value(api_key, auth_scheme))
        self._transport = transport
        self._proxy = proxy
        self._http = LoopBoundClient(
            lambda: httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                headers=self._headers,
                proxy=self._proxy,
            )
        )

    def _get_client(self) -> httpx.AsyncClient:
        return self._http.get()

    def _payload(self, request: LLMRequest, stream: bool) -> dict[str, Any]:
        raw_messages = request.extra.get("messages")
        if isinstance(raw_messages, list) and raw_messages:
            system, messages = _anthropic_messages(raw_messages)
        else:
            system = "\n\n".join(
                m.content for m in request.messages if m.role == "system"
            )
            messages = [
                {"role": m.role, "content": m.content}
                for m in request.messages
                if m.role in ("user", "assistant")
            ]
        if not messages:
            messages = [{"role": "user", "content": ""}]
        temperature = (
            request.temperature if request.temperature is not None else self.temperature
        )
        payload: dict[str, Any] = {
            "model": request.extra.get("model") or self.model,
            "max_tokens": (
                request.max_tokens
                if request.max_tokens is not None
                else self.max_tokens
            ),
            "messages": messages,
            "stream": stream,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if system:
            payload["system"] = system
        if request.stop:
            payload["stop_sequences"] = request.stop
        if "tools" in request.extra:
            tools = _anthropic_tools(request.extra.get("tools"))
            if tools:
                payload["tools"] = tools
        if "tool_choice" in request.extra:
            choice = _anthropic_tool_choice(request.extra.get("tool_choice"))
            if choice is not None:
                payload["tool_choice"] = choice
        response_format = request.response_format
        if isinstance(response_format, dict):
            wrapped = response_format.get("json_schema")
            schema = None
            schema_name = "structured_response"
            if isinstance(wrapped, dict):
                schema = wrapped.get("schema")
                schema_name = str(wrapped.get("name") or schema_name)
            elif isinstance(response_format.get("schema"), dict):
                schema = response_format.get("schema")
            if isinstance(schema, dict):
                tools_payload = payload.get("tools")
                if not isinstance(tools_payload, list):
                    tools_payload = []
                    payload["tools"] = tools_payload
                tools_payload.append(
                    {
                        "name": schema_name,
                        "description": "Return the structured response matching the schema.",
                        "input_schema": schema,
                    }
                )
                payload["tool_choice"] = {"type": "tool", "name": schema_name}
        for key, value in request.extra.items():
            if key not in {"model", "messages", "tools", "tool_choice"}:
                payload[key] = value
        return payload

    async def complete(self, request: LLMRequest) -> LLMResponse:
        async def _call() -> LLMResponse:
            response = await self._get_client().post(
                f"{self.base_url}/messages",
                json=self._payload(request, stream=False),
                headers=request.headers or None,
            )
            response.raise_for_status()
            data = response.json()
            content = data.get("content", [])
            blocks = content if isinstance(content, list) else []
            text = "".join(
                str(block.get("text", ""))
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            )
            reasoning = "".join(
                str(block.get("thinking", ""))
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "thinking"
            )
            if request.response_format:
                for block in blocks:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        input_value = block.get("input")
                        if isinstance(input_value, dict):
                            text = json.dumps(
                                input_value, ensure_ascii=False, default=str
                            )
                        break
            raw_usage = data.get("usage") or {}
            return LLMResponse(
                text=text,
                raw=data,
                finish_reason=data.get("stop_reason"),
                usage={
                    "prompt_tokens": int(raw_usage.get("input_tokens") or 0),
                    "completion_tokens": int(raw_usage.get("output_tokens") or 0),
                },
                reasoning=reasoning,
            )

        return await with_retry(
            _call,
            attempts=self.retry_attempts,
            base_delay=self.retry_backoff,
        )

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        return with_stream_retry(
            lambda: self._stream_once(request),
            attempts=self.retry_attempts,
            base_delay=self.retry_backoff,
        )

    async def _stream_once(
        self, request: LLMRequest
    ) -> AsyncIterator[LLMResponseChunk]:
        prompt_tokens = 0
        completion_tokens = 0
        finish_reason: str | None = None
        async with self._get_client().stream(
            "POST",
            f"{self.base_url}/messages",
            json=self._payload(request, stream=True),
            headers=request.headers or None,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    blob = json.loads(data)
                except ValueError:
                    continue
                blob_type = blob.get("type")
                if blob_type == "message_start":
                    usage = (blob.get("message") or {}).get("usage") or {}
                    prompt_tokens = int(usage.get("input_tokens") or 0)
                elif blob_type == "content_block_start":
                    index = int(blob.get("index") or 0)
                    block = blob.get("content_block") or {}
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        raw_id = block.get("id")
                        raw_name = block.get("name")
                        input_value = block.get("input")
                        arguments = (
                            json.dumps(input_value, ensure_ascii=False, default=str)
                            if isinstance(input_value, dict) and input_value
                            else ""
                        )
                        yield LLMResponseChunk(
                            tool_calls=[
                                ToolCallDelta(
                                    index=index,
                                    id=str(raw_id) if raw_id else None,
                                    name=str(raw_name) if raw_name else None,
                                    arguments=arguments,
                                )
                            ]
                        )
                    elif isinstance(block, dict) and block.get("type") == "text":
                        text = block.get("text")
                        if text:
                            yield LLMResponseChunk(text=str(text))
                    elif isinstance(block, dict) and block.get("type") == "thinking":
                        thinking = block.get("thinking")
                        if thinking:
                            yield LLMResponseChunk(reasoning=str(thinking))
                elif blob_type == "content_block_delta":
                    delta = blob.get("delta") or {}
                    if not isinstance(delta, dict):
                        continue
                    delta_type = delta.get("type")
                    if delta_type == "input_json_delta":
                        partial = delta.get("partial_json")
                        if partial:
                            yield LLMResponseChunk(
                                tool_calls=[
                                    ToolCallDelta(
                                        index=int(blob.get("index") or 0),
                                        arguments=str(partial),
                                    )
                                ]
                            )
                    elif delta_type == "thinking_delta":
                        thinking = delta.get("thinking")
                        if thinking:
                            yield LLMResponseChunk(reasoning=str(thinking))
                    else:
                        text = delta.get("text")
                        if text:
                            yield LLMResponseChunk(text=str(text))
                elif blob_type == "message_delta":
                    delta = blob.get("delta") or {}
                    reason = delta.get("stop_reason") or blob.get("stop_reason")
                    if reason is not None:
                        finish_reason = str(reason)
                    usage = blob.get("usage") or {}
                    if usage.get("output_tokens") is not None:
                        completion_tokens = int(usage.get("output_tokens") or 0)
        usage_payload: dict[str, Any] | None = None
        if prompt_tokens or completion_tokens:
            usage_payload = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            }
        if usage_payload is not None or finish_reason is not None:
            yield LLMResponseChunk(
                text="",
                finish_reason=finish_reason,
                usage=usage_payload,
            )

    async def aclose(self) -> None:
        await self._http.aclose()


def anthropic_llm(
    api_key: str | None = None,
    model: str = "claude-3-5-sonnet-latest",
    **kwargs: Any,
) -> AnthropicProvider | None:
    """Builds an Anthropic provider (key from ANTHROPIC_API_KEY).

    Optional knobs in env or kwargs: ANTHROPIC_PROXY / proxy,
    ANTHROPIC_AUTH_HEADER / auth_header (default x-api-key),
    ANTHROPIC_AUTH_SCHEME / auth_scheme (default raw key).
    """
    import os

    if api_key is None:
        api_key = kwargs.get("api_key") or os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    kwargs.setdefault("proxy", os.getenv("ANTHROPIC_PROXY") or None)
    kwargs.setdefault(
        "auth_header",
        os.getenv("ANTHROPIC_AUTH_HEADER") or "x-api-key",
    )
    scheme = kwargs.get("auth_scheme") or os.getenv("ANTHROPIC_AUTH_SCHEME")
    kwargs["auth_scheme"] = scheme if scheme else None
    return AnthropicProvider(api_key=api_key, model=model, **kwargs)
