"""Demo scaffolding — not part of the masking pattern.

A real application writes exactly one line:

    resources.llm = MaskingLLM(from_env(), detectors=[...])

You do **not** write a provider subclass to use masking. These two helpers only
exist so the demo runs without a key and can show what crossed the wire:

- `OfflineAnalyst` answers from the masked table deterministically, so
  `python -m examples.masking` works offline and tests are stable;
- `RecordingProvider` keeps the last request/reply so `main.py` can print them.

Both are ordinary `LLMProvider` implementations; masking wraps whichever
provider you pass to `build_llm()`.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)


class OfflineAnalyst(LLMProvider):
    """A deterministic model that can only see the masked payload."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        payload = request.messages[-1].content
        if request.response_format is not None:
            return LLMResponse(text=json.dumps(report(payload), ensure_ascii=False))
        return LLMResponse(text=analyse(payload))

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        response = await self.complete(request)
        yield LLMResponseChunk(text=response.text, finish_reason="stop")


class RecordingProvider(LLMProvider):
    """Keeps the last request and the raw reply, then forwards.

    In production this is what a trace already gives you (`RecordingLLM`); here
    it is a demo aid so the CLI can print the wire and the un-restored answer.
    """

    def __init__(self, inner: LLMProvider):
        self._inner = inner
        self.last_payload = ""
        self.last_answer = ""

    @staticmethod
    def _transcript(request: LLMRequest) -> str:
        return "\n\n".join(
            f"[{message.role}]\n{message.content}" for message in request.messages
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.last_payload = self._transcript(request)
        response = await self._inner.complete(request)
        self.last_answer = response.text
        return response

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.last_payload = self._transcript(request)
        parts: list[str] = []
        async for chunk in self._inner.stream(request):
            parts.append(chunk.text)
            yield chunk
        self.last_answer = "".join(parts)


def rows(payload: str) -> list[dict[str, str]]:
    """The CSV block of a prompt, parsed the way the model would read it."""
    lines = payload.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("ID,"))
    table = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith("EMP-"):
            break
        table.append(line)
    return list(csv.DictReader(io.StringIO("\n".join(table))))


def _ranked(table: list[dict[str, str]]) -> list[dict[str, str]]:
    return sorted(table, key=lambda row: int(row["Salary"]), reverse=True)


def _department(table: list[dict[str, str]]) -> tuple[str, int]:
    totals: Counter[str] = Counter()
    for row in table:
        totals[row["Department"]] += int(row["Salary"])
    return totals.most_common(1)[0]


def report(payload: str) -> dict[str, Any]:
    """The typed answer, using the placeholder names it was given."""
    table = rows(payload)
    ranked = _ranked(table)
    top = ranked[0]
    department, cost = _department(table)
    average = sum(int(row["Salary"]) for row in table) / len(table)
    return {
        "highest": {
            "name": top["FullName"],
            "email": top["Email"],
            "phone": top["Phone"],
            "salary": int(top["Salary"]),
        },
        "top3": [row["FullName"] for row in ranked[:3]],
        "department": department,
        "department_cost": cost,
        "average_salary": round(average),
    }


def analyse(payload: str) -> str:
    """The free-text answer, using the placeholder names it was given."""
    table = rows(payload)
    ranked = _ranked(table)
    top = ranked[0]
    department, cost = _department(table)
    average = sum(int(row["Salary"]) for row in table) / len(table)
    podium = "; ".join(
        f"{index}. {row['FullName']} ({row['Salary']})"
        for index, row in enumerate(ranked[:3], start=1)
    )
    return "\n".join(
        [
            f"1. Highest paid: {top['FullName']} "
            f"({top['Email']}, {top['Phone']}) — {top['Salary']}.",
            f"2. Top 3 by salary: {podium}.",
            f"3. Highest department cost: {department} — {cost}.",
            f"4. Average salary: {average:,.0f}.",
        ]
    )


__all__ = [
    "OfflineAnalyst",
    "RecordingProvider",
    "analyse",
    "report",
    "rows",
]
