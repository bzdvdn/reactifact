"""Native tool calling through Anthropic and Gemini providers."""

from __future__ import annotations

import asyncio
import json

import httpx
from reactifact import Context, RuntimeResources, tool
from reactifact.providers import (
    AnthropicProvider,
    LLMRequest,
    LLMResponse,
    Message,
)
from reactifact.providers.gemini import GeminiProvider
from reactifact.tools import ToolLoop
from reactifact.tools.native import parse_tool_calls
from reactifact.tools.use import ToolUse

CALLS: list[tuple[str, str]] = []


@tool
async def search(q: str) -> str:
    """Search docs."""
    CALLS.append(("search", q))
    return f"result:{q}"


ANTHROPIC_TOOL_COMPLETION = {
    "content": [
        {"type": "text", "text": "Checking."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "search",
            "input": {"q": "x"},
        },
    ],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 3, "output_tokens": 2},
}
ANTHROPIC_FINAL_COMPLETION = {
    "content": [{"type": "text", "text": "done"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 4, "output_tokens": 1},
}
ANTHROPIC_TOOL_SSE = (
    'data: {"type":"message_start","message":{"usage":{"input_tokens":3}}}\n\n'
    'data: {"type":"content_block_start","index":0,"content_block":'
    '{"type":"tool_use","id":"toolu_1","name":"search","input":{}}}\n\n'
    'data: {"type":"content_block_delta","index":0,"delta":'
    '{"type":"input_json_delta","partial_json":"{\\"q\\":"}}\n\n'
    'data: {"type":"content_block_delta","index":0,"delta":'
    '{"type":"input_json_delta","partial_json":"\\"x\\"}"}}\n\n'
    'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},'
    '"usage":{"output_tokens":2}}\n\n'
    'data: {"type":"message_stop"}\n\n'
)
ANTHROPIC_FINAL_SSE = (
    'data: {"type":"content_block_start","index":0,"content_block":'
    '{"type":"text","text":""}}\n\n'
    'data: {"type":"content_block_delta","index":0,"delta":'
    '{"type":"text_delta","text":"done"}}\n\n'
    'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
    '"usage":{"output_tokens":1}}\n\n'
    'data: {"type":"message_stop"}\n\n'
)

GEMINI_TOOL_COMPLETION = {
    "candidates": [
        {
            "content": {
                "parts": [{"functionCall": {"name": "search", "args": {"q": "x"}}}]
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
}
GEMINI_FINAL_COMPLETION = {
    "candidates": [
        {
            "content": {"parts": [{"text": "done"}]},
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 1},
}
GEMINI_TOOL_SSE = (
    'data: {"candidates":[{"content":{"parts":[{"functionCall":'
    '{"name":"search","args":{"q":"x"}}}]}}]}\n\n'
    'data: {"candidates":[{"content":{"parts":[]},"finishReason":"STOP"}],'
    '"usageMetadata":{"promptTokenCount":3,"candidatesTokenCount":2}}\n\n'
)
GEMINI_FINAL_SSE = (
    'data: {"candidates":[{"content":{"parts":[{"text":"done"}]},'
    '"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":4,'
    '"candidatesTokenCount":1}}\n\n'
)


def test_parse_tool_calls_reads_anthropic_and_gemini_shapes() -> None:
    anthropic = LLMResponse(text="", raw=ANTHROPIC_TOOL_COMPLETION)
    calls = parse_tool_calls(anthropic)
    assert [(c.id, c.name, c.args, c.parse_error) for c in calls] == [
        ("toolu_1", "search", {"q": "x"}, "")
    ]

    gemini = LLMResponse(text="", raw=GEMINI_TOOL_COMPLETION)
    calls = parse_tool_calls(gemini)
    assert [(c.name, c.args) for c in calls] == [("search", {"q": "x"})]
    assert calls[0].id

    malformed = LLMResponse(
        text="",
        raw={
            "content": [
                {"type": "tool_use", "id": "t1", "name": "search", "input": "{bad"}
            ]
        },
    )
    calls = parse_tool_calls(malformed)
    assert calls[0].args == {}
    assert calls[0].parse_error.startswith("invalid JSON arguments")


def test_anthropic_tool_loop_complete_translates_messages_and_tools() -> None:
    CALLS.clear()
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(200, json=ANTHROPIC_TOOL_COMPLETION)
        return httpx.Response(200, json=ANTHROPIC_FINAL_COMPLETION)

    provider = AnthropicProvider(
        api_key="k",
        max_tokens=123,
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(
        ToolLoop(
            system="sys",
            user="q",
            tools=[search],
        ).run(Context(resources=RuntimeResources(llm=provider)))
    )

    assert result.text == "done"
    assert CALLS == [("search", "x")]
    assert len(seen) == 2
    first = seen[0]
    assert first["system"] == "sys"
    assert first["messages"] == [{"role": "user", "content": "q"}]
    assert first["tools"] == [
        {
            "name": "search",
            "description": "Search docs.",
            "input_schema": search.schema,
        }
    ]
    assert first["tool_choice"] == {"type": "auto"}

    second = seen[1]
    messages = second["messages"]
    assert messages[0] == {"role": "user", "content": "q"}
    assistant_blocks = messages[1]["content"]
    assert assistant_blocks[0] == {"type": "text", "text": "Checking."}
    assert assistant_blocks[1] == {
        "type": "tool_use",
        "id": "toolu_1",
        "name": "search",
        "input": {"q": "x"},
    }
    tool_result = messages[2]["content"][0]
    assert tool_result == {
        "type": "tool_result",
        "tool_use_id": "toolu_1",
        "content": "result:x",
    }


def test_anthropic_tool_loop_streams_tool_use_deltas() -> None:
    CALLS.clear()
    calls = 0
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen.append(json.loads(request.content))
        sse = ANTHROPIC_TOOL_SSE if calls == 1 else ANTHROPIC_FINAL_SSE
        return httpx.Response(
            200,
            content=sse.encode(),
            headers={"content-type": "text/event-stream"},
        )

    provider = AnthropicProvider(
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(
        ToolLoop(
            system="sys",
            user="q",
            tools=[search],
            stream=True,
        ).run(Context(resources=RuntimeResources(llm=provider)))
    )

    assert result.text == "done"
    assert CALLS == [("search", "x")]
    assert calls == 2
    assert seen[0]["stream"] is True
    tool_block = next(
        block
        for block in seen[1]["messages"][1]["content"]
        if block["type"] == "tool_use"
    )
    assert tool_block["id"] == "toolu_1"
    assert tool_block["name"] == "search"
    assert tool_block["input"] == {"q": "x"}


def test_gemini_tool_loop_complete_translates_messages_and_tools() -> None:
    CALLS.clear()
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(200, json=GEMINI_TOOL_COMPLETION)
        return httpx.Response(200, json=GEMINI_FINAL_COMPLETION)

    provider = GeminiProvider(
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(
        ToolLoop(
            system="sys",
            user="q",
            tools=[search],
        ).run(Context(resources=RuntimeResources(llm=provider)))
    )

    assert result.text == "done"
    assert CALLS == [("search", "x")]
    assert len(seen) == 2
    first = seen[0]
    assert first["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert first["contents"] == [{"role": "user", "parts": [{"text": "q"}]}]
    declaration = first["tools"][0]["functionDeclarations"][0]
    assert declaration["name"] == "search"
    assert declaration["description"] == "Search docs."
    assert declaration["parameters"] == search.schema
    assert first["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"

    second = seen[1]
    contents = second["contents"]
    assert contents[0] == {"role": "user", "parts": [{"text": "q"}]}
    assert contents[1] == {
        "role": "model",
        "parts": [{"functionCall": {"name": "search", "args": {"q": "x"}}}],
    }
    assert contents[2] == {
        "role": "user",
        "parts": [
            {
                "functionResponse": {
                    "name": "search",
                    "response": {"result": "result:x"},
                }
            }
        ],
    }


def test_gemini_tool_loop_streams_function_calls() -> None:
    CALLS.clear()
    calls = 0
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen.append(json.loads(request.content))
        sse = GEMINI_TOOL_SSE if calls == 1 else GEMINI_FINAL_SSE
        return httpx.Response(
            200,
            content=sse.encode(),
            headers={"content-type": "text/event-stream"},
        )

    provider = GeminiProvider(
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(
        ToolLoop(
            system="sys",
            user="q",
            tools=[search],
            stream=True,
        ).run(Context(resources=RuntimeResources(llm=provider)))
    )

    assert result.text == "done"
    assert CALLS == [("search", "x")]
    assert calls == 2
    contents = seen[1]["contents"]
    assert contents[1]["parts"][0]["functionCall"] == {
        "name": "search",
        "args": {"q": "x"},
    }
    assert contents[2]["parts"][0]["functionResponse"]["name"] == "search"


def test_provider_plain_text_paths_remain_unchanged() -> None:
    """Non-tool requests keep the existing simple payloads."""
    anthropic = AnthropicProvider(
        api_key="k",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"content": [{"type": "text", "text": "ok"}]},
            )
        ),
    )
    payload = anthropic._payload(
        LLMRequest(messages=[Message.system("S"), Message.user("U")]),
        stream=False,
    )
    assert payload["messages"] == [{"role": "user", "content": "U"}]
    assert payload["system"] == "S"

    gemini = GeminiProvider(
        api_key="k",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
            )
        ),
    )
    payload = gemini._payload(
        LLMRequest(messages=[Message.system("S"), Message.user("U")]),
        stream=False,
    )
    assert payload["contents"] == [{"role": "user", "parts": [{"text": "U"}]}]
    assert payload["systemInstruction"] == {"parts": [{"text": "S"}]}


def test_anthropic_tool_use_native_mode_uses_provider_tool_calls() -> None:
    CALLS.clear()
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(200, json=ANTHROPIC_TOOL_COMPLETION)
        return httpx.Response(200, json=ANTHROPIC_FINAL_COMPLETION)

    provider = AnthropicProvider(
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    engine = ToolUse("sys", [search], mode="native")
    context = Context(resources=RuntimeResources(llm=provider))
    out = asyncio.run(engine._native_loop(context, "q"))
    assert out == "done"
    assert CALLS == [("search", "x")]
    assert len(seen) == 2
    assert seen[1]["tools"][0]["input_schema"] == search.schema
