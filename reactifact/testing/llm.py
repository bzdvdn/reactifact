"""Scripted LLM providers for deterministic tests.

`FakeLLM` returns one canned response forever; `ScriptedLLM` / `QueueLLM`
consume a list, which is what a multi-round agent or a tool loop needs.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator, Iterable
from typing import Any

from ..providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
)
from ..tools.native import parse_tool_calls

ResponseSpec = LLMResponse | str | dict[str, Any]


class ScriptedLLM(LLMProvider):
    """Returns queued responses in order; each completion consumes one.

    `raw=True` accepts OpenAI response bodies (`choices[0].message` and
    `usage`) so native `tool_calls` can be scripted exactly as a provider
    would return them. The raw body is preserved on `LLMResponse.raw`, which
    is what `RecordingLLM`/`run_tool_loop` read.
    """

    def __init__(
        self,
        responses: Iterable[ResponseSpec],
        *,
        raw: bool = False,
    ) -> None:
        self.responses = list(responses)
        self.raw = raw
        #: Requests received so far, in order (useful for prompt assertions).
        self.calls: list[LLMRequest] = []

    def _next(self) -> LLMResponse:
        if not self.responses:
            raise RuntimeError("ScriptedLLM: no response left in the queue")
        item = self.responses.pop(0)
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, str):
            return LLMResponse(text=item)
        if isinstance(item, dict) and self.raw:
            body = copy.deepcopy(item)
            choices = body.get("choices") or []
            message = (
                (choices[0] or {}).get("message", {})
                if choices and isinstance(choices[0], dict)
                else {}
            )
            text = message.get("content") or ""
            usage = dict(body.get("usage") or {})
            finish_reason = (
                choices[0].get("finish_reason")
                if choices and isinstance(choices[0], dict)
                else None
            )
            reasoning = (
                message.get("reasoning_content") or message.get("reasoning") or ""
            )
            return LLMResponse(
                text=str(text or ""),
                raw=body,
                finish_reason=finish_reason,
                usage=usage,
                reasoning=str(reasoning or ""),
            )
        raise TypeError(
            "ScriptedLLM expects LLMResponse, str, or a dict with raw=True; "
            f"got {type(item).__name__}"
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        return self._next()

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        response = await self.complete(request)
        tool_deltas = [
            ToolCallDelta(
                index=index,
                id=call.id or None,
                name=call.name or None,
                arguments=json.dumps(call.args, ensure_ascii=False),
            )
            for index, call in enumerate(parse_tool_calls(response))
        ]
        if response.text or response.reasoning:
            yield LLMResponseChunk(
                text=response.text,
                finish_reason=response.finish_reason,
                usage=response.usage or None,
                tool_calls=tool_deltas,
                raw=response.raw,
                reasoning=response.reasoning,
            )
        elif tool_deltas or response.usage:
            yield LLMResponseChunk(
                text="",
                finish_reason=response.finish_reason,
                usage=response.usage or None,
                tool_calls=tool_deltas,
                raw=response.raw,
            )


#: Familiar name for a queue of responses.
QueueLLM = ScriptedLLM


__all__ = ["QueueLLM", "ResponseSpec", "ScriptedLLM"]
