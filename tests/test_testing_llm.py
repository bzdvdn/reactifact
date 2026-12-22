"""`ScriptedLLM` / `QueueLLM` — queued deterministic providers."""

from __future__ import annotations

import asyncio

import pytest
from reactifact.providers import LLMRequest, LLMResponse, Message
from reactifact.testing import QueueLLM, ScriptedLLM
from reactifact.tools.native import NativeStreamAccumulator, ToolCall


def _request() -> LLMRequest:
    return LLMRequest(messages=[Message("user", "hi")])


def test_scripted_llm_returns_queued_responses_in_order():
    llm = ScriptedLLM(["first", LLMResponse(text="second")])

    assert asyncio.run(llm.complete(_request())).text == "first"
    assert asyncio.run(llm.complete(_request())).text == "second"
    assert len(llm.calls) == 2


def test_scripted_llm_accepts_raw_openai_bodies():
    llm = ScriptedLLM(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "search", "arguments": "{}"},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }
        ],
        raw=True,
    )

    response = asyncio.run(llm.complete(_request()))

    assert response.text == ""
    assert response.finish_reason == "tool_calls"
    assert response.raw["choices"][0]["message"]["tool_calls"][0]["id"] == "c1"
    assert response.usage == {"prompt_tokens": 3, "completion_tokens": 1}


def test_scripted_llm_exhaustion_is_loud():
    llm = QueueLLM([])

    with pytest.raises(RuntimeError, match="no response left"):
        asyncio.run(llm.complete(_request()))


def test_scripted_llm_stream_emits_raw_tool_calls_as_deltas() -> None:
    llm = ScriptedLLM(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {
                                        "name": "search",
                                        "arguments": '{"q": "x"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }
        ],
        raw=True,
    )

    async def collect() -> list:
        return [chunk async for chunk in llm.stream(_request())]

    chunks = asyncio.run(collect())
    accumulator = NativeStreamAccumulator()
    for chunk in chunks:
        accumulator.feed(chunk)
    assert accumulator.tool_calls() == [
        ToolCall(id="c1", name="search", args={"q": "x"})
    ]
    assert accumulator.usage == {"prompt_tokens": 3, "completion_tokens": 1}
    assert chunks[-1].finish_reason == "tool_calls"
