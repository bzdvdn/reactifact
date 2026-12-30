"""Tool pacing: rate limits, concurrency cap and per-tool circuit breaker."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from reactifact import RuntimeResources, tool
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.tools import (
    CircuitBreakerPolicy,
    ToolCatalog,
    ToolLoop,
    ToolPacing,
    ToolRateLimit,
)


def test_tool_rate_limit_token_bucket_with_fake_clock() -> None:
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(round(seconds, 3))
        now[0] += seconds

    limiter = ToolRateLimit(
        2.0,
        burst=2,
        clock=lambda: now[0],
        sleep=fake_sleep,
    )

    async def scenario() -> None:
        await limiter.acquire()
        await limiter.acquire()
        await limiter.acquire()  # third needs a token; waits 0.5s
        await limiter.acquire()  # waits another 0.5s

    asyncio.run(scenario())
    assert sleeps == [0.5, 0.5]
    with pytest.raises(ValueError, match="rate_per_second"):
        ToolRateLimit(0)
    with pytest.raises(ValueError, match="burst"):
        ToolRateLimit(1, burst=0)


def test_circuit_breaker_opens_after_failures_and_recovers_after_cooldown() -> None:
    now = [0.0]
    policy = CircuitBreakerPolicy(failure_threshold=2, cooldown_seconds=5.0)
    pacing = ToolPacing(circuit_breaker=policy, clock=lambda: now[0])

    async def scenario() -> None:
        assert pacing.blocked_reason("http") is None
        pacing.record("http", ok=False)
        assert pacing.blocked_reason("http") is None
        pacing.record("http", ok=False)
        reason = pacing.blocked_reason("http")
        assert reason is not None and reason.startswith("CIRCUIT_OPEN:")
        assert "5.0s" in reason
        # Other tools are independent.
        assert pacing.blocked_reason("db") is None
        # After cooldown, one half-open trial is allowed; a failure reopens.
        now[0] += 5.5
        assert pacing.blocked_reason("http") is None
        pacing.record("http", ok=False)
        assert pacing.blocked_reason("http") is not None
        now[0] += 6.0
        assert pacing.blocked_reason("http") is None
        pacing.record("http", ok=True)
        assert pacing.blocked_reason("http") is None
        pacing.record("http", ok=False)
        assert pacing.blocked_reason("http") is None  # streak reset by success

    asyncio.run(scenario())
    with pytest.raises(ValueError, match="failure_threshold"):
        CircuitBreakerPolicy(failure_threshold=0)
    with pytest.raises(ValueError, match="cooldown_seconds"):
        CircuitBreakerPolicy(cooldown_seconds=-1)
    with pytest.raises(ValueError, match="max_concurrent"):
        ToolPacing(max_concurrent=0)


class _ScriptedLLM(LLMProvider):
    def __init__(self, scripts: list[dict[str, Any]]) -> None:
        self.scripts = list(scripts)
        from reactifact.providers import Message

        self.requests: list[LLMRequest] = []
        self._message_cls = Message

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        body = (
            self.scripts.pop(0)
            if self.scripts
            else {"choices": [{"message": {"content": "done"}}]}
        )
        message = (body.get("choices") or [{}])[0].get("message", {})
        return LLMResponse(text=message.get("content") or "", raw=body)

    async def stream(self, request: LLMRequest) -> AsyncIterator[Any]:
        raise AssertionError("not streaming")
        yield  # pragma: no cover


def _calls(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": "{}",
                            },
                        }
                        for call_id, name in pairs
                    ],
                }
            }
        ]
    }


def _answer() -> dict[str, Any]:
    return {"choices": [{"message": {"content": "done"}}]}


def test_tool_loop_global_concurrency_cap_and_catalog_metadata() -> None:
    active = 0
    peak = 0

    @tool(parallel_safe=False, timeout=2.5, concurrency_key="shared")
    async def slow() -> str:
        """Slow tool."""
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return "ok"
        finally:
            active -= 1

    llm = _ScriptedLLM([_calls(("1", "slow"), ("2", "slow")), _answer()])
    loop = ToolLoop(
        system="s",
        user="u",
        tools=[slow],
        tool_pacing=ToolPacing(max_concurrent=1),
        parallel=True,
    )
    result = asyncio.run(loop.run(RuntimeResources(llm=llm)))
    assert result.text == "done" and peak == 1

    catalog = ToolCatalog(tools=[slow])
    item = catalog.search("slow")[0]
    assert item["parallel_safe"] is False
    assert item["has_concurrency_key"] is True
    assert item["timeout"] == 2.5


def test_tool_loop_circuit_breaker_blocks_repeated_failing_tool() -> None:
    executions = 0

    @tool
    async def flaky() -> str:
        """Always fails."""
        nonlocal executions
        executions += 1
        raise RuntimeError("downstream down")

    llm = _ScriptedLLM(
        [
            _calls(("1", "flaky")),
            _calls(("2", "flaky")),
            _answer(),
        ]
    )
    loop = ToolLoop(
        system="s",
        user="u",
        tools=[flaky],
        tool_pacing=ToolPacing(
            circuit_breaker=CircuitBreakerPolicy(
                failure_threshold=1, cooldown_seconds=60
            )
        ),
    )
    result = asyncio.run(loop.run(RuntimeResources(llm=llm)))
    assert result.text == "done"
    assert executions == 1
    assert len(result.observations) == 2
    assert "downstream down" in result.observations[0].error
    blocked = result.observations[1]
    assert blocked.error.startswith("CIRCUIT_OPEN:")
    assert blocked.error_info is not None
    assert blocked.error_info.code == "CIRCUIT_OPEN"
    assert blocked.error_info.retryable is False
