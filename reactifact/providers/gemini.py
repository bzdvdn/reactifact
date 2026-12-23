"""Google Gemini — native contract (generativelanguage API).

Chat (`generateContent`/`streamGenerateContent`) and image generation (image
modal parts in the same endpoint). Unlike OpenAI-compatible providers, auth is
`x-goog-api-key: <key>` (raw key, no prefix) — but header/scheme and proxy are
configurable like everywhere else.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .._httpx import LoopBoundClient
from ._retry import with_retry, with_stream_retry
from .chat import _network_knobs
from .contracts import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
    auth_value,
)
from .image import ImageProvider

_DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"


def _model_path(model: str) -> str:
    return model if model.startswith("models/") else f"models/{model}"


def _parts_text(parts: list[dict[str, Any]]) -> str:
    return "".join(
        p.get("text", "") for p in parts if p.get("text") and not p.get("thought")
    )


def _parts_reasoning(parts: list[dict[str, Any]]) -> str:
    return "".join(
        p.get("text", "") for p in parts if p.get("text") and p.get("thought")
    )


def _gemini_args(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _gemini_response(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {"result": value}
        return parsed if isinstance(parsed, dict) else {"result": parsed}
    return {"result": value} if value is not None else {}


def _append_gemini_content(
    contents: list[dict[str, Any]], role: str, parts: list[dict[str, Any]]
) -> None:
    if parts and contents and contents[-1]["role"] == role:
        contents[-1]["parts"].extend(parts)
        return
    if parts:
        contents.append({"role": role, "parts": parts})


def _gemini_contents(
    raw_messages: list[Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}
    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        part: dict[str, Any]
        role = str(item.get("role") or "user")
        content = item.get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
            continue
        if role in ("user", "tool"):
            if role == "tool":
                call_id = str(item.get("tool_call_id") or "")
                name = str(
                    item.get("name") or call_names.get(call_id) or call_id or "tool"
                )
                part = {
                    "functionResponse": {
                        "name": name,
                        "response": _gemini_response(content),
                    }
                }
            else:
                part = {"text": str(content or "")}
            _append_gemini_content(contents, "user", [part])
            continue
        if role == "assistant":
            parts: list[dict[str, Any]] = []
            if content:
                parts.append({"text": str(content)})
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
                    call_id = str(call.get("id") or "")
                    if call_id:
                        call_names[call_id] = name
                    parts.append(
                        {
                            "functionCall": {
                                "name": name,
                                "args": _gemini_args(function.get("arguments")),
                            }
                        }
                    )
            _append_gemini_content(contents, "model", parts)
    return system_parts, contents


def _gemini_tools(raw_tools: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_tools, list):
        return []
    declarations: list[dict[str, Any]] = []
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
        declaration: dict[str, Any] = {
            "name": name,
            "parameters": function.get("parameters")
            or {"type": "object", "properties": {}},
        }
        description = function.get("description")
        if description:
            declaration["description"] = str(description)
        declarations.append(declaration)
    return [{"functionDeclarations": declarations}] if declarations else []


def _gemini_tool_config(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    mode = {
        "auto": "AUTO",
        "any": "ANY",
        "required": "ANY",
        "none": "NONE",
    }.get(value)
    return {"functionCallingConfig": {"mode": mode}} if mode else None


class GeminiProvider(LLMProvider):
    """Gemini (Google AI Studio) chat provider, native contract.

    `contents` carries user/model turns; the system instruction is passed
    separately in `systemInstruction`. `response_format` uses
    `generationConfig.response_mime_type` (e.g. application/json). Native tool
    calling maps `tools`/`functionCall`/`functionResponse` history and streams
    function calls as `ToolCallDelta`s.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.0-flash",
        base_url: str = _DEFAULT_BASE,
        timeout: float = 120.0,
        transport: Any | None = None,
        proxy: str | None = None,
        auth_header: str = "x-goog-api-key",
        auth_scheme: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        retry_attempts: int = 3,
        retry_backoff: float = 0.5,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.retry_attempts = retry_attempts
        self.retry_backoff = retry_backoff
        self._headers = {"Content-Type": "application/json"}
        self._headers[auth_header] = auth_value(api_key, auth_scheme)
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
            system_parts, contents = _gemini_contents(raw_messages)
        else:
            contents = []
            system_parts = []
            for m in request.messages:
                if m.role == "system":
                    system_parts.append(m.content)
                else:
                    role = "model" if m.role == "assistant" else "user"
                    contents.append({"role": role, "parts": [{"text": m.content}]})
        if not contents:
            contents = [{"role": "user", "parts": [{"text": ""}]}]
        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n".join(system_parts)}]
            }
        temperature = (
            request.temperature if request.temperature is not None else self.temperature
        )
        max_tokens = (
            request.max_tokens if request.max_tokens is not None else self.max_tokens
        )
        generation: dict[str, Any] = {}
        if temperature is not None:
            generation["temperature"] = temperature
        if max_tokens is not None:
            generation["maxOutputTokens"] = max_tokens
        if request.stop:
            generation["stopSequences"] = request.stop
        if request.response_format:
            generation["response_mime_type"] = "application/json"
            response_format = request.response_format
            schema: Any = None
            if isinstance(response_format, dict):
                wrapped = response_format.get("json_schema")
                if isinstance(wrapped, dict):
                    schema = wrapped.get("schema")
                elif isinstance(response_format.get("schema"), dict):
                    schema = response_format.get("schema")
            if isinstance(schema, dict):
                generation["responseSchema"] = schema
        payload["generationConfig"] = generation
        if "tools" in request.extra:
            tools = _gemini_tools(request.extra.get("tools"))
            if tools:
                payload["tools"] = tools
        if "tool_choice" in request.extra:
            config = _gemini_tool_config(request.extra.get("tool_choice"))
            if config is not None:
                payload["toolConfig"] = config
        for key, value in request.extra.items():
            if key not in {"model", "messages", "tools", "tool_choice"}:
                payload[key] = value
        return payload

    def _parse(self, data: dict[str, Any]) -> LLMResponse:
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", []) or []
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            text=_parts_text(parts),
            raw=data,
            finish_reason=candidate.get("finishReason"),
            usage={
                "prompt_tokens": usage.get("promptTokenCount", 0),
                "completion_tokens": usage.get("candidatesTokenCount", 0),
                "total_tokens": usage.get("totalTokenCount", 0),
            },
            reasoning=_parts_reasoning(parts),
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = request.extra.get("model") or self.model

        async def _call() -> LLMResponse:
            response = await self._get_client().post(
                f"{self.base_url}/{_model_path(model)}:generateContent",
                json=self._payload(request, stream=False),
                headers=request.headers or None,
            )
            response.raise_for_status()
            return self._parse(response.json())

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
        model = request.extra.get("model") or self.model
        usage: dict[str, Any] | None = None
        finish_reason: str | None = None
        tool_index = 0
        async with self._get_client().stream(
            "POST",
            f"{self.base_url}/{_model_path(model)}:streamGenerateContent?alt=sse",
            json=self._payload(request, stream=True),
            headers=request.headers or None,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data:
                    continue
                try:
                    blob = _json(data)
                except ValueError:
                    continue
                meta = blob.get("usageMetadata")
                if meta:
                    usage = {
                        "prompt_tokens": meta.get("promptTokenCount", 0),
                        "completion_tokens": meta.get("candidatesTokenCount", 0),
                    }
                    if meta.get("totalTokenCount") is not None:
                        usage["total_tokens"] = meta.get("totalTokenCount", 0)
                candidates = blob.get("candidates") or []
                candidate = (
                    candidates[0]
                    if candidates and isinstance(candidates[0], dict)
                    else {}
                )
                reason = candidate.get("finishReason")
                if reason is not None:
                    finish_reason = str(reason)
                content = candidate.get("content") or {}
                text_parts: list[str] = []
                reasoning_parts: list[str] = []
                tool_deltas: list[ToolCallDelta] = []
                for part in content.get("parts", []) or []:
                    if not isinstance(part, dict):
                        continue
                    text = part.get("text")
                    if text:
                        if part.get("thought"):
                            reasoning_parts.append(str(text))
                        else:
                            text_parts.append(str(text))
                    function_call = part.get("functionCall")
                    if isinstance(function_call, dict):
                        name = function_call.get("name")
                        call_id = function_call.get("id")
                        args = function_call.get("args", {})
                        arguments = (
                            args
                            if isinstance(args, str)
                            else json.dumps(args, ensure_ascii=False, default=str)
                        )
                        tool_deltas.append(
                            ToolCallDelta(
                                index=tool_index,
                                id=str(call_id) if call_id else None,
                                name=str(name) if name is not None else None,
                                arguments=arguments,
                            )
                        )
                        tool_index += 1
                if text_parts or reasoning_parts or tool_deltas:
                    yield LLMResponseChunk(
                        text="".join(text_parts),
                        tool_calls=tool_deltas,
                        reasoning="".join(reasoning_parts),
                    )
        if usage is not None or finish_reason is not None:
            yield LLMResponseChunk(
                text="",
                finish_reason=finish_reason,
                usage=usage,
            )

    async def aclose(self) -> None:
        await self._http.aclose()


class GeminiImageProvider(ImageProvider):
    """Image generation via Gemini's image-modal parts (`inlineData`)."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.0-flash-exp",
        base_url: str = _DEFAULT_BASE,
        timeout: float = 120.0,
        transport: Any | None = None,
        proxy: str | None = None,
        auth_header: str = "x-goog-api-key",
        auth_scheme: str | None = None,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._headers = {"Content-Type": "application/json"}
        self._headers[auth_header] = auth_value(api_key, auth_scheme)
        self._transport = transport
        self._proxy = proxy
        self._chat = GeminiProvider(
            api_key=api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            proxy=proxy,
            auth_header=auth_header,
            auth_scheme=auth_scheme,
        )

    async def generate(self, prompt: str, **params: Any) -> bytes | None:
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        if params.get("aspect_ratio"):
            payload["generationConfig"]["imageConfig"] = {
                "aspectRatio": params["aspect_ratio"]
            }

        async def _call() -> dict[str, Any]:
            response = await self._chat._get_client().post(
                f"{self.base_url}/{_model_path(self.model)}:generateContent",
                json=payload,
            )
            response.raise_for_status()
            return dict(response.json())

        data = await with_retry(
            _call,
            attempts=self._chat.retry_attempts,
            base_delay=self._chat.retry_backoff,
        )
        parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        for part in parts:
            inline = part.get("inlineData") or {}
            if inline.get("data"):
                return base64.b64decode(inline["data"])
        return None

    async def aclose(self) -> None:
        await self._chat.aclose()


def _json(text: str) -> dict[str, Any]:
    import json

    return dict(json.loads(text))


def gemini_llm(
    api_key: str | None = None,
    model: str = "gemini-2.0-flash",
    base_url: str = _DEFAULT_BASE,
    **kwargs: Any,
) -> GeminiProvider | None:
    """Builds a Gemini chat provider (key from GEMINI_API_KEY).

    Knobs: GEMINI_PROXY / GEMINI_AUTH_HEADER / GEMINI_AUTH_SCHEME.
    """
    import os

    if api_key is None:
        api_key = kwargs.get("api_key") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None
    merged = {**_network_knobs("GEMINI", kwargs), **kwargs}
    return GeminiProvider(api_key=api_key, model=model, base_url=base_url, **merged)


def gemini_image(
    api_key: str | None = None,
    model: str = "gemini-2.0-flash-exp",
    base_url: str = _DEFAULT_BASE,
    **kwargs: Any,
) -> GeminiImageProvider | None:
    """Builds a Gemini image generator (key from GEMINI_API_KEY)."""
    import os

    if api_key is None:
        api_key = kwargs.get("api_key") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None
    merged = {**_network_knobs("GEMINI", kwargs), **kwargs}
    return GeminiImageProvider(
        api_key=api_key, model=model, base_url=base_url, **merged
    )
