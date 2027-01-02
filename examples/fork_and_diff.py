"""Fork-and-diff: branch a checkpoint, change config, diff the result.

    .venv/bin/python -m examples.fork_and_diff

Offline and deterministic. The base run calls the LLM for `draft` and the
initial `review`; each fork starts from the checkpoint after `draft`, changes
the `Style` artifact, and re-runs only `review` — the shared draft prefix is
not executed (or sent to the model) again. This is Reactifact's counterpart to
an event-sourced fork-and-diff workflow.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Context, Flow, RuntimeResources
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)


class Topic(BaseModel):
    text: str


class Style(BaseModel):
    tone: str = "neutral"


class Draft(BaseModel):
    text: str


class Review(BaseModel):
    text: str


class CountingLLM(LLMProvider):
    """Deterministic offline provider that records every model call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        prompt = request.messages[-1].content
        self.calls.append(prompt)
        if prompt.startswith("draft:"):
            text = "DRAFT(" + prompt.split(":", 1)[1].strip() + ")"
        elif prompt.startswith("review[") and "]: " in prompt:
            head, draft = prompt.split("]: ", 1)
            tone = head[len("review[") :]
            text = f"{tone.upper()}: {draft}"
        else:
            text = f"ECHO: {prompt}"
        return LLMResponse(text=text)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        response = await self.complete(request)
        yield LLMResponseChunk(text=response.text)


async def draft(topic: Topic, llm: LLMProvider) -> Artifact[Draft]:
    response = await llm.complete(
        LLMRequest(messages=[Message(role="user", content=f"draft: {topic.text}")])
    )
    return Artifact(Draft(text=response.text or ""), id="draft:1")


async def review(
    draft: Artifact[Draft],
    style: Style,
    llm: LLMProvider,
) -> Artifact[Review]:
    response = await llm.complete(
        LLMRequest(
            messages=[
                Message(
                    role="user",
                    content=f"review[{style.tone}]: {draft.data.text}",
                )
            ]
        )
    )
    return Artifact(Review(text=response.text or ""), id="review:1")


FLOW = Flow("fork-and-diff")
_topic = FLOW.input(Topic)
_style = FLOW.input(Style)
_draft = FLOW.node(
    draft,
    inputs={"topic": _topic},
    name="draft",
    provenance=None,
)
_review = FLOW.node(
    review,
    inputs={"draft": _draft, "style": _style.changed},
    name="review",
    provenance=None,
)
FLOW.output(_review)


def _diff_snapshots(left: Context, right: Context) -> dict[str, dict[str, Any]]:
    before = left.snapshot()
    after = right.snapshot()
    return {
        "added": {key: after[key] for key in sorted(after.keys() - before.keys())},
        "removed": {key: before[key] for key in sorted(before.keys() - after.keys())},
        "changed": {
            key: {"left": before[key], "right": after[key]}
            for key in sorted(before.keys() & after.keys())
            if before[key] != after[key]
        },
    }


async def run_fork_and_diff() -> dict[str, Any]:
    llm = CountingLLM()
    resources = RuntimeResources(llm=llm)
    base = Context(resources=resources)
    base.create(Topic(text="distributed tracing"), id="topic:1")
    base.create(Style(tone="neutral"), id="style:1")
    app = FLOW.compile(validate=False)
    await app.runtime(base).arun()
    base_calls = list(llm.calls)
    checkpoints = base.checkpoints()
    draft_checkpoint = next(cp for cp in checkpoints if cp.author == "draft")
    snapshot = base.at(draft_checkpoint)

    forks: dict[str, Context] = {}
    fork_calls: dict[str, list[str]] = {}
    for tone in ("concise", "bold"):
        fork = snapshot.branch(name=f"fork-{tone}")
        fork.update("style:1", Style(tone=tone))
        before = len(llm.calls)
        await app.runtime(fork).arun()
        forks[tone] = fork
        fork_calls[tone] = llm.calls[before:]

    diff = _diff_snapshots(forks["concise"], forks["bold"])
    draft_before = snapshot.get("draft:1")
    draft_after_concise = forks["concise"].get("draft:1")
    draft_after_bold = forks["bold"].get("draft:1")
    return {
        "base_version": base.version,
        "checkpoint_version": draft_checkpoint.version,
        "checkpoint_author": draft_checkpoint.author,
        "base_calls": base_calls,
        "fork_calls": fork_calls,
        "total_calls": len(llm.calls),
        "draft_calls": sum(1 for call in llm.calls if call.startswith("draft:")),
        "draft_unchanged": (
            draft_before is not None
            and draft_after_concise is not None
            and draft_after_bold is not None
            and draft_before.data == draft_after_concise.data == draft_after_bold.data
        ),
        "reviews": {
            tone: fork.latest(Review).data.text  # type: ignore[union-attr]
            for tone, fork in forks.items()
        },
        "diff": diff,
    }


async def main() -> None:
    report = await run_fork_and_diff()
    print("fork-and-diff — checkpoint -> two forks -> structural diff (offline)\n")
    print(
        f"base: checkpoint v{report['checkpoint_version']} after "
        f"{report['checkpoint_author']!r}; LLM calls: {len(report['base_calls'])}"
    )
    for tone in ("concise", "bold"):
        print(
            f"fork {tone:<7}: {len(report['fork_calls'][tone])} new LLM call(s) "
            f"-> {report['reviews'][tone]}"
        )
    print(
        f"shared draft prefix: draft LLM calls={report['draft_calls']} "
        f"(unchanged={report['draft_unchanged']})"
    )
    print("structural diff between forks:")
    for key, values in report["diff"]["changed"].items():
        left = values["left"]
        right = values["right"]
        left_repr = left.get("tone") or left.get("text") or left
        right_repr = right.get("tone") or right.get("text") or right
        print(f"  changed {key}: {left_repr!r} -> {right_repr!r}")
    for key in report["diff"]["added"]:
        print(f"  added   {key}")
    for key in report["diff"]["removed"]:
        print(f"  removed {key}")
    assert report["checkpoint_author"] == "draft"
    assert report["draft_calls"] == 1
    assert report["draft_unchanged"] is True
    assert report["total_calls"] == len(report["base_calls"]) + 2
    assert set(report["diff"]["changed"]) == {"style:1", "review:1"}


if __name__ == "__main__":
    asyncio.run(main())
