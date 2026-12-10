import asyncio
import json

from reactifact import Context, RuntimeResources, tool
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.tools.native import (
    ToolCall,
    native_complete,
    parse_textual_tool_calls,
    parse_tool_calls,
    tools_payload,
)


@tool
async def check_pods(namespace: str) -> str:
    """Check pods."""
    return f"pods ok in {namespace}"


@tool(destructive=True)
async def restart_pod(name: str) -> str:
    """Restart a pod."""
    return f"restarted {name}"


class ScriptedRawLLM(LLMProvider):
    """Returns a fixed raw OpenAI-wire response body, and records the
    payload-relevant request fields it was called with."""

    def __init__(self, raw: dict):
        self.raw = raw
        self.last_extra: dict | None = None
        self.last_messages: list | None = None

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.last_extra = request.extra
        self.last_messages = request.messages
        message = self.raw["choices"][0]["message"]
        return LLMResponse(text=message.get("content") or "", raw=self.raw)

    async def stream(self, request):
        yield LLMResponse(text="")


def test_tools_payload_wraps_tool_schema_as_openai_function():
    payload = tools_payload([check_pods, restart_pod])
    assert payload[0]["type"] == "function"
    assert payload[0]["function"]["name"] == "check_pods"
    assert payload[0]["function"]["description"] == "Check pods."
    assert payload[0]["function"]["parameters"] == check_pods.schema
    assert payload[1]["function"]["name"] == "restart_pod"


def test_tools_payload_accepts_a_dict_too():
    payload = tools_payload({"check_pods": check_pods})
    assert len(payload) == 1
    assert payload[0]["function"]["name"] == "check_pods"


def test_parse_tool_calls_extracts_and_parses_arguments():
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {
                                    "name": "check_pods",
                                    "arguments": json.dumps({"namespace": "checkout"}),
                                },
                            }
                        ]
                    }
                }
            ]
        },
    )
    calls = parse_tool_calls(response)
    assert calls == [
        ToolCall(id="call_1", name="check_pods", args={"namespace": "checkout"})
    ]


def test_parse_tool_calls_empty_when_none_present():
    response = LLMResponse(text="hi", raw={"choices": [{"message": {"content": "hi"}}]})
    assert parse_tool_calls(response) == []


def test_parse_tool_calls_tolerates_malformed_arguments_json():
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {
                                    "name": "check_pods",
                                    "arguments": "{not json",
                                },
                            }
                        ]
                    }
                }
            ]
        },
    )
    calls = parse_tool_calls(response)
    assert calls == [ToolCall(id="call_1", name="check_pods", args={})]


def test_parse_tool_calls_handles_non_dict_raw():
    assert parse_tool_calls(LLMResponse(text="hi", raw=None)) == []
    assert parse_tool_calls(LLMResponse(text="hi", raw="not a dict")) == []


def test_native_complete_sends_messages_and_tools_via_extra():
    llm = ScriptedRawLLM({"choices": [{"message": {"content": "ok"}}]})
    ctx = Context(resources=RuntimeResources(llm=llm))
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    response = asyncio.run(native_complete(ctx, messages=messages, tools=[check_pods]))

    assert response is not None
    assert response.text == "ok"
    assert llm.last_extra["messages"] == messages
    assert llm.last_extra["tools"][0]["function"]["name"] == "check_pods"


def test_native_complete_accepts_resources_or_a_provider_directly():
    llm = ScriptedRawLLM({"choices": [{"message": {"content": "ok"}}]})
    resources = RuntimeResources(llm=llm)
    messages = [{"role": "user", "content": "hi"}]

    from_resources = asyncio.run(native_complete(resources, messages=messages))
    from_provider = asyncio.run(native_complete(llm, messages=messages))

    assert from_resources is not None and from_resources.text == "ok"
    assert from_provider is not None and from_provider.text == "ok"


def test_native_complete_also_populates_typed_messages_as_a_fallback():
    llm = ScriptedRawLLM({"choices": [{"message": {"content": "ok"}}]})
    ctx = Context(resources=RuntimeResources(llm=llm))
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "call_1", "function": {"name": "check_pods", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "pods ok"},
    ]

    asyncio.run(native_complete(ctx, messages=messages))

    assert [m.role for m in llm.last_messages] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert [m.content for m in llm.last_messages] == ["s", "u", "", "pods ok"]


def test_native_complete_omits_tools_when_none_given():
    llm = ScriptedRawLLM({"choices": [{"message": {"content": "ok"}}]})
    ctx = Context(resources=RuntimeResources(llm=llm))

    asyncio.run(native_complete(ctx, messages=[{"role": "user", "content": "hi"}]))

    assert "tools" not in llm.last_extra
    assert "tool_choice" not in llm.last_extra


def test_native_complete_returns_none_without_a_provider():
    ctx = Context(resources=RuntimeResources())
    response = asyncio.run(
        native_complete(ctx, messages=[{"role": "user", "content": "hi"}])
    )
    assert response is None


def test_native_complete_returns_none_on_provider_error():
    class FailingLLM(LLMProvider):
        async def complete(self, request):
            raise RuntimeError("boom")

        async def stream(self, request):
            yield LLMResponse(text="")

    ctx = Context(resources=RuntimeResources(llm=FailingLLM()))
    response = asyncio.run(
        native_complete(ctx, messages=[{"role": "user", "content": "hi"}])
    )
    assert response is None


def test_parse_tool_calls_accepts_dict_arguments() -> None:
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {
                                    "name": "check_pods",
                                    "arguments": {"namespace": "checkout"},
                                },
                            }
                        ]
                    }
                }
            ]
        },
    )
    assert parse_tool_calls(response) == [
        ToolCall(id="call_1", name="check_pods", args={"namespace": "checkout"})
    ]


def test_parse_tool_calls_ignores_non_dict_payloads() -> None:
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            "not-a-call",
                            {
                                "id": "call_2",
                                "function": {"name": "x", "arguments": ["not", "json"]},
                            },
                        ]
                    }
                }
            ]
        },
    )
    assert parse_tool_calls(response) == [ToolCall(id="call_2", name="x", args={})]


def test_native_complete_maps_unknown_roles_to_user() -> None:
    llm = ScriptedRawLLM({"choices": [{"message": {"content": "ok"}}]})
    ctx = Context(resources=RuntimeResources(llm=llm))

    asyncio.run(
        native_complete(
            ctx,
            messages=[{"role": "developer", "content": "be nice"}],
        )
    )

    assert llm.last_messages is not None
    assert llm.last_messages[0].role == "user"


def test_parse_tool_calls_synthesizes_missing_and_duplicate_ids():
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {"function": {"name": "a", "arguments": "{}"}},
                            {
                                "id": "same",
                                "function": {"name": "b", "arguments": "{}"},
                            },
                            {
                                "id": "same",
                                "function": {"name": "c", "arguments": "{}"},
                            },
                        ]
                    }
                }
            ]
        },
    )

    calls = parse_tool_calls(response)

    assert calls[0].id == "call_0"
    assert calls[1].id == "same"
    assert calls[2].id == "call_2"
    assert len({call.id for call in calls}) == 3


def test_parse_textual_tool_calls_can_start_after_previous_calls():
    text = '<tool_call>{"name": "search", "arguments": {"q": "x"}}</tool_call>'

    first = parse_textual_tool_calls(text, start=0)
    second = parse_textual_tool_calls(text, start=1)
    custom = parse_textual_tool_calls(text, id_prefix="turn", start=5)

    assert first[0].id == "textual:0"
    assert second[0].id == "textual:1"
    assert custom[0].id == "turn:5"
