"""Provider parity phase 2: reasoning, structured output, usage/stop reasons."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
from reactifact.masking import MaskingLLM, RegexDetector
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.providers.anthropic import AnthropicProvider
from reactifact.providers.chat import OpenAICompatProvider
from reactifact.providers.gemini import GeminiProvider
from reactifact.tracing.tracer import RecordingLLM

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
}


def _sse(*events: dict[str, Any]) -> bytes:
    return ("".join(f"data: {json.dumps(event)}\n\n" for event in events)).encode()


def test_anthropic_complete_reasoning_usage_and_stop_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "thinking", "thinking": "plan", "signature": "sig"},
                    {"type": "text", "text": "answer"},
                ],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 7, "output_tokens": 3},
            },
        )

    provider = AnthropicProvider(api_key="k", transport=httpx.MockTransport(handler))
    response = asyncio.run(provider.complete(LLMRequest(messages=[Message.user("hi")])))
    assert response.text == "answer"
    assert response.reasoning == "plan"
    assert response.finish_reason == "end_turn"
    assert response.usage == {"prompt_tokens": 7, "completion_tokens": 3}


def test_anthropic_stream_reasoning_usage_and_stop_reason() -> None:
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "plan "},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "more"},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "text_delta", "text": "answer"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ]
    provider = AnthropicProvider(
        api_key="k",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                content=_sse(*events),
                headers={"content-type": "text/event-stream"},
            )
        ),
    )

    async def collect() -> list[LLMResponseChunk]:
        return [
            chunk
            async for chunk in provider.stream(
                LLMRequest(messages=[Message.user("hi")])
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.text for chunk in chunks) == "answer"
    assert "".join(chunk.reasoning for chunk in chunks) == "plan more"
    final = chunks[-1]
    assert final.finish_reason == "end_turn"
    assert final.usage == {"prompt_tokens": 5, "completion_tokens": 2}


def test_anthropic_structured_output_uses_native_tool_choice() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_structured",
                        "name": "answer_schema",
                        "input": {"answer": "42"},
                    }
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 3, "output_tokens": 1},
            },
        )

    provider = AnthropicProvider(api_key="k", transport=httpx.MockTransport(handler))
    response = asyncio.run(
        provider.complete(
            LLMRequest(
                messages=[Message.user("hi")],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "answer_schema", "schema": SCHEMA},
                },
            )
        )
    )
    assert json.loads(response.text) == {"answer": "42"}
    payload = seen[0]
    assert payload["tools"] == [
        {
            "name": "answer_schema",
            "description": "Return the structured response matching the schema.",
            "input_schema": SCHEMA,
        }
    ]
    assert payload["tool_choice"] == {"type": "tool", "name": "answer_schema"}


def test_gemini_complete_reasoning_usage_and_stop_reason() -> None:
    provider = GeminiProvider(
        api_key="k",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "plan", "thought": True},
                                    {"text": "answer"},
                                ]
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 6,
                        "candidatesTokenCount": 2,
                        "totalTokenCount": 8,
                    },
                },
            )
        ),
    )
    response = asyncio.run(provider.complete(LLMRequest(messages=[Message.user("hi")])))
    assert response.text == "answer"
    assert response.reasoning == "plan"
    assert response.finish_reason == "STOP"
    assert response.usage == {
        "prompt_tokens": 6,
        "completion_tokens": 2,
        "total_tokens": 8,
    }


def test_gemini_stream_reasoning_usage_and_stop_reason() -> None:
    events = [
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "plan", "thought": True},
                        ]
                    }
                }
            ]
        },
        {
            "candidates": [
                {
                    "content": {"parts": [{"text": "answer"}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 5,
                "candidatesTokenCount": 2,
                "totalTokenCount": 7,
            },
        },
    ]
    provider = GeminiProvider(
        api_key="k",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                content=_sse(*events),
                headers={"content-type": "text/event-stream"},
            )
        ),
    )

    async def collect() -> list[LLMResponseChunk]:
        return [
            chunk
            async for chunk in provider.stream(
                LLMRequest(messages=[Message.user("hi")])
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.text for chunk in chunks) == "answer"
    assert "".join(chunk.reasoning for chunk in chunks) == "plan"
    final = chunks[-1]
    assert final.finish_reason == "STOP"
    assert final.usage == {
        "prompt_tokens": 5,
        "completion_tokens": 2,
        "total_tokens": 7,
    }


def test_gemini_structured_output_sets_response_schema() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"answer": "42"}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3},
            },
        )

    provider = GeminiProvider(api_key="k", transport=httpx.MockTransport(handler))
    response = asyncio.run(
        provider.complete(
            LLMRequest(
                messages=[Message.user("hi")],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "answer_schema", "schema": SCHEMA},
                },
            )
        )
    )
    assert json.loads(response.text) == {"answer": "42"}
    generation = seen[0]["generationConfig"]
    assert generation["response_mime_type"] == "application/json"
    assert generation["responseSchema"] == SCHEMA


def test_openai_compat_reasoning_complete_and_stream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("stream"):
            events = [
                {
                    "choices": [
                        {
                            "delta": {"reasoning_content": "plan"},
                            "finish_reason": None,
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "content": "answer",
                                "reasoning": " more",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 2},
                },
            ]
            return httpx.Response(
                200,
                content=_sse(*events),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "answer",
                            "reasoning_content": "plan",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            },
        )

    provider = OpenAICompatProvider(
        "https://example.test/v1",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    response = asyncio.run(provider.complete(LLMRequest(messages=[Message.user("hi")])))
    assert response.text == "answer"
    assert response.reasoning == "plan"
    assert response.finish_reason == "stop"
    assert response.usage == {"prompt_tokens": 4, "completion_tokens": 2}

    async def collect() -> list[LLMResponseChunk]:
        return [
            chunk
            async for chunk in provider.stream(
                LLMRequest(messages=[Message.user("hi")])
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.text for chunk in chunks) == "answer"
    assert "".join(chunk.reasoning for chunk in chunks) == "plan more"
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage == {"prompt_tokens": 4, "completion_tokens": 2}


class _ReasoningLLM(LLMProvider):
    def __init__(self, *, stream: bool) -> None:
        self.stream_flag = stream

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="answer", reasoning="plan")

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        yield LLMResponseChunk(reasoning="plan")
        yield LLMResponseChunk(text="answer", finish_reason="stop")


def test_masking_preserves_reasoning_complete_and_stream() -> None:
    class EchoReasoning(LLMProvider):
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.requests.append(request)
            user = request.messages[-1].content
            return LLMResponse(
                text=f"answer {user}",
                reasoning=f"think {user}",
            )

        async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
            self.requests.append(request)
            user = request.messages[-1].content
            yield LLMResponseChunk(reasoning=f"think {user} ")
            yield LLMResponseChunk(text=f"answer {user}", finish_reason="stop")

    inner = EchoReasoning()
    masking = MaskingLLM(inner, detectors=[RegexDetector()])
    response = asyncio.run(
        masking.complete(LLMRequest(messages=[Message.user("write user@example.com")]))
    )
    assert response.reasoning == "think write user@example.com"
    assert response.text == "answer write user@example.com"
    assert "user@example.com" not in inner.requests[-1].messages[-1].content

    async def collect() -> list[LLMResponseChunk]:
        return [
            chunk
            async for chunk in masking.stream(
                LLMRequest(messages=[Message.user("write user@example.com")])
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.reasoning for chunk in chunks) == (
        "think write user@example.com "
    )
    assert "".join(chunk.text for chunk in chunks) == "answer write user@example.com"


def test_recording_llm_records_reasoning_complete_and_stream() -> None:
    calls: list[Any] = []
    recorder = RecordingLLM(_ReasoningLLM(stream=False), calls.append, lambda: "a")
    response = asyncio.run(recorder.complete(LLMRequest(messages=[Message.user("hi")])))
    assert response.reasoning == "plan"
    assert calls[-1].reasoning == "plan"
    assert calls[-1].response == "answer"

    async def collect() -> list[LLMResponseChunk]:
        return [
            chunk
            async for chunk in recorder.stream(
                LLMRequest(messages=[Message.user("hi")])
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.reasoning for chunk in chunks) == "plan"
    assert "".join(chunk.text for chunk in chunks) == "answer"
    assert calls[-1].reasoning == "plan"
    assert calls[-1].response == "answer"
