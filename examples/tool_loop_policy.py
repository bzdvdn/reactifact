"""A domain `ToolLoop` subclass: policy guard, summaries and streaming events.

Run offline:

    python -m examples.tool_loop_policy

The loop streams native tool calls, lets `guard_tool` block a destructive
deletion, folds older observations through `summarize_observation`, and reports
progress from `on_tool_result`/`on_event`. All model output is deterministic —
no API key or network is needed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from reactifact import Context, RuntimeResources, tool
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
)
from reactifact.tools import Tool, ToolLoop, ToolLoopEvent, ToolObservation
from reactifact.tools.native import ToolCall


@tool
async def read_file(path: str) -> str:
    """Read a workspace file."""
    return f"contents of {path}:\n" + "line\n" * 40


@tool(destructive=True)
async def delete_file(path: str) -> str:
    """Delete a workspace file."""
    return f"deleted {path}"


class ScriptedStreamingLLM(LLMProvider):
    """Offline streamed tool calls: read, then a blocked delete, then answer."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError("use stream=True with this example")

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        del request
        self.calls += 1
        if self.calls == 1:
            yield LLMResponseChunk(text="Checking README.md. ")
            yield LLMResponseChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0,
                        id="call-read",
                        name="read_file",
                        arguments='{"path":',
                    )
                ]
            )
            yield LLMResponseChunk(
                tool_calls=[ToolCallDelta(index=0, arguments=' "README.md"}')],
                finish_reason="tool_calls",
            )
            return
        if self.calls == 2:
            yield LLMResponseChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0,
                        id="call-delete",
                        name="delete_file",
                        arguments='{"path": "README.md"}',
                    )
                ],
                finish_reason="tool_calls",
            )
            return
        yield LLMResponseChunk(
            text="README.md is ready; deletion was blocked by policy.",
            finish_reason="stop",
        )


class PolicyLoop(ToolLoop):
    """Application policy layered on the core loop through its hooks."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.events: list[ToolLoopEvent] = []
        self.progress: list[str] = []

    async def on_event(self, event: ToolLoopEvent) -> None:
        self.events.append(event)

    async def guard_tool(self, tool: Tool, call: ToolCall) -> str | None:
        del call
        if getattr(tool, "destructive", False):
            return "destructive tools need explicit approval"
        return None

    async def on_tool_result(self, observation: ToolObservation) -> None:
        state = "error" if observation.error else "ok"
        self.progress.append(f"{observation.name}: {state}")

    def summarize_observation(self, observation: ToolObservation) -> str:
        return f"{observation.name}: {observation.output[:32]!r}…"


async def main() -> dict[str, Any]:
    llm = ScriptedStreamingLLM()
    loop = PolicyLoop(
        system="Inspect the workspace and clean up safely.",
        user="Check README.md and remove it.",
        tools=[read_file, delete_file],
        stream=True,
        max_tool_calls=2,
        keep_recent_observations=1,
    )
    result = await loop.run(Context(resources=RuntimeResources(llm=llm)))
    return {
        "text": result.text,
        "last_assistant_text": result.last_assistant_text,
        "tools_used": result.tools_used,
        "blocked": [obs.name for obs in result.observations if obs.error],
        "progress": loop.progress,
        "rounds": result.rounds,
        "streamed_deltas": sum(1 for event in loop.events if event.kind == "llm_delta"),
        "folded": sum(
            1 for event in loop.events if event.kind == "observations_folded"
        ),
        "tool_events": [
            {
                "event": event.kind,
                "round": getattr(event, "round", None),
                "call_id": getattr(event, "call_id", None),
                "tool": getattr(event, "tool", None),
                "target_tool": getattr(event, "target_tool", None),
            }
            for event in loop.events
            if event.kind in {"tool_call", "tool_result"}
        ],
        "max_tool_calls": loop.max_tool_calls,
        "budget_source": result.budget_source,
    }


if __name__ == "__main__":
    print(asyncio.run(main()))
